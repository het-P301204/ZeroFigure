"""Compression engine: ``compress`` and ``analyze_compression`` operations.

Pipeline (see docs/CONTRACTS.md):

1. validate input/output, authenticate, signed-document guard, disk-space check;
2. lossless structural pass (always first);
3. image pass for lossy modes, or the target-size search;
4. final serialisation into an :class:`AtomicOutput` temp file;
5. QA verification (``verify_documents``) — any FAIL discards the output;
6. optional protection (``zerofigure.encryption.protect.apply_protection``);
7. commit.  If the result is not smaller than the input, nothing is written
   (status ``kept_original``).
"""
from __future__ import annotations

import os
import shutil
import time
from typing import Any

import pikepdf

from zerofigure.compression.lossless import StructureReport, run_lossless, save_pdf
from zerofigure.compression.modes import CompressionSettings, settings_for
from zerofigure.compression.target import TargetOutcome, run_image_pass, search_target
from zerofigure.security.paths import (AtomicOutput, ensure_disk_space, long_path, validate_input_file,
                                       validate_output_path)
from zerofigure.utils.fmt import human_size, percent_saved
from zerofigure.utils.pdfio import count_signatures, file_size, is_encrypted
from zerofigure.workers.types import (FAIL, FAILED, KEPT_ORIGINAL, SUCCESS, WARN, WARNING, Check,
                                      OperationError, OperationResult, OutputFile, TaskContext)

VERIFY_LEVELS = ("quick", "standard", "thorough")


def _remove(path: str | os.PathLike | None, keep: tuple = ()) -> None:
    if not path or str(path) in {str(k) for k in keep if k}:
        return
    try:
        os.remove(long_path(path))
    except OSError:
        pass


def _page_count(path: str) -> int | None:
    try:
        import pikepdf
        with pikepdf.open(long_path(path)) as pdf:
            return len(pdf.pages)
    except Exception:
        return None


def _write_final(candidate: str, dst: str, settings: CompressionSettings, ctx: TaskContext) -> None:
    """Final serialisation: re-save when linearising, otherwise a byte copy of the candidate."""
    if settings.linearize:
        import pikepdf
        with pikepdf.open(long_path(candidate)) as pdf:
            save_pdf(pdf, long_path(dst), settings, linearize=True, ctx=ctx)
    else:
        shutil.copyfile(long_path(candidate), long_path(dst))


def _subset_fonts(candidate: str, settings: CompressionSettings, ctx: TaskContext,
                  warnings: list[str]) -> str | None:
    """Optional font subsetting (custom mode). Accepted only if text and rendering are unchanged."""
    from zerofigure.utils.pdfio import mupdf
    from zerofigure.validation.verify import verify_documents

    pymupdf = mupdf()
    tmp1 = str(ctx.temp_file(".pdf"))
    tmp2 = str(ctx.temp_file(".pdf"))
    try:
        with pymupdf.open(long_path(candidate)) as doc:
            if doc.is_form_pdf:
                warnings.append("Font subsetting was skipped because the form fields may need complete fonts.")
                return None
            doc.subset_fonts()
            doc.save(tmp1, garbage=1, deflate=True)
        import pikepdf
        with pikepdf.open(tmp1) as pdf:
            save_pdf(pdf, tmp2, settings)
        _remove(tmp1)
        if file_size(tmp2) >= file_size(candidate):
            _remove(tmp2)
            return None
        checks = verify_documents(candidate, tmp2, mode="lossless", level="quick", ctx=ctx,
                                  expect_lossless=False, options={"max_ssim_pages": 3})
        bad = [c for c in checks if c.status == FAIL or (c.name.startswith("Visual") and c.status != "pass")]
        if bad:
            warnings.append("Font subsetting was skipped because it would have changed the document.")
            _remove(tmp2)
            return None
        return tmp2
    except Exception:
        _remove(tmp1)
        _remove(tmp2)
        warnings.append("Font subsetting failed and was skipped.")
        return None


def _reduction_message(before: int, after: int) -> str:
    return f"Reduced {human_size(before)} → {human_size(after)} ({percent_saved(before, after):.1f}% smaller)"


def compress_file(params: dict, ctx: TaskContext) -> OperationResult:
    """Compress one PDF according to ``params`` (see the ``compress`` op in CONTRACTS)."""
    t0 = time.perf_counter()
    ctx = ctx or TaskContext.null()
    src_in = params.get("input")
    src = str(validate_input_file(src_in, kind="pdf"))
    out_path = validate_output_path(params.get("output"), [src])
    mode = str(params.get("mode") or "balanced").strip().lower()
    settings = settings_for(mode, params.get("custom"))
    if params.get("strip_metadata"):
        settings.strip_metadata = True
    level = str(params.get("verify") or "standard").lower()
    if level not in VERIFY_LEVELS:
        level = "standard"
    password = params.get("password") or None
    protect = params.get("protect") or None
    target_bytes: int | None = None
    if mode == "target":
        try:
            target_bytes = int(params.get("target_bytes") or 0)
        except (TypeError, ValueError):
            target_bytes = 0
        if target_bytes <= 0:
            raise OperationError("Enter a target size greater than zero.", code="bad_target")

    in_size = file_size(src)
    result = OperationResult(op="compress", inputs=[src], input_size=in_size)
    warnings: list[str] = []

    # ---- 1. checks --------------------------------------------------------------------
    ctx.stage("Analysing document", 0.0)
    ctx.check()
    # MuPDF open: validates password, rejects unreadable / page-less files early.
    from zerofigure.utils.pdfio import open_pdf
    probe = open_pdf(src, password, validate=False)
    probe.close()
    signatures = count_signatures(src, password)
    if signatures and not params.get("allow_signature_invalidation"):
        raise OperationError(
            f"This PDF is digitally signed ({signatures} signature(s)). Compressing it rewrites the file and "
            "would invalidate the signature(s). Enable 'allow signature invalidation' to continue anyway.",
            code="signed_document")
    if signatures:
        warnings.append(f"The {signatures} digital signature(s) in the original are not valid in the output.")
    ensure_disk_space(out_path.parent, in_size)
    ensure_disk_space(ctx.temp_dir(), in_size * 2)
    preserved_encryption = False
    if not protect and is_encrypted(src):
        # Never strip protection as a side effect of compression: carry the original permissions
        # (and the open password, when one is required) over to the output, re-encrypted with AES-256.
        protect, note = _preserve_protection(src, password)
        preserved_encryption = True
        if note:
            warnings.append(note)
    if settings.show_warning:
        warnings.append("Maximum compression visibly reduces image quality — check the result before sharing it.")

    temps: list[str] = []
    stages: list[dict[str, Any]] = [{"name": "original", "size": in_size}]
    images = {"total": 0, "recompressed": 0, "downsampled": 0, "skipped": 0}
    image_notes: dict[str, int] = {}
    target_info: dict[str, Any] = {"requested": target_bytes, "achieved": None, "met": None, "reason": ""}
    used_settings = settings
    try:
        # ---- 2. lossless structure -------------------------------------------------------
        ctx.stage("Optimising structure", 0.03)
        base = str(ctx.temp_file(".pdf"))
        temps.append(base)
        struct: StructureReport = run_lossless(src, base, settings, ctx.scaled(0.03, 0.35), password)
        warnings.extend(struct.warnings)
        base_size = file_size(base)
        stages.append({"name": "structure", "size": base_size})
        candidate = base

        # ---- 3. images / target -------------------------------------------------------------
        if mode == "target":
            ctx.stage("Optimising images", 0.35)
            outcome: TargetOutcome = search_target(
                base, int(target_bytes or 0), settings, ctx.scaled(0.35, 0.78),
                allow_lossy=bool(params.get("allow_lossy", True)),
                min_quality=int(params.get("min_quality") or 40), min_dpi=int(params.get("min_dpi") or 72))
            candidate = outcome.chosen.path
            if candidate != base:
                temps.append(candidate)
            used_settings = outcome.chosen.settings
            rep = outcome.chosen.report
            if rep is not None:
                images = rep.counts()
                image_notes = dict(rep.reasons)
                stages.append({"name": "images", "size": outcome.chosen.size})
            target_info.update({"met": outcome.met, "reason": outcome.reason, "attempts": outcome.attempts})
        elif settings.lossy:
            ctx.stage("Optimising images", 0.35)
            lossy_path = str(ctx.temp_file(".pdf"))
            path, rep = run_image_pass(base, lossy_path, settings, ctx.scaled(0.35, 0.75))
            images = rep.counts()
            image_notes = dict(rep.reasons)
            if path != base:
                temps.append(path)
                if file_size(path) < base_size:
                    candidate = path
            stages.append({"name": "images", "size": file_size(candidate)})

        if settings.subset_fonts:
            subset = _subset_fonts(candidate, settings, ctx.scaled(0.75, 0.78), warnings)
            if subset:
                temps.append(subset)
                candidate = subset
                stages.append({"name": "fonts", "size": file_size(candidate)})

        lossy = images["recompressed"] > 0
        cand_size = file_size(candidate)
        details: dict[str, Any] = {
            "mode": mode, "settings": used_settings.to_dict(), "stages": stages, "target": target_info,
            "images": images, "original_kept": False, "lossy": lossy,
            "structure": struct.to_dict(), "verify_level": level, "image_notes": image_notes,
            "encryption_preserved": preserved_encryption,
        }
        result.details = details
        target_info["achieved"] = cand_size

        # ---- kept original? ----------------------------------------------------------------
        if cand_size >= in_size:
            return _kept_original(result, in_size, cand_size, protect, target_bytes, warnings, t0)

        # ---- 4. write --------------------------------------------------------------------------
        ctx.stage("Writing output", 0.78)
        with AtomicOutput(out_path) as ao:
            plain = str(ao.tmp) if not protect else str(ctx.temp_file(".pdf"))
            if protect:
                temps.append(plain)
            _write_final(candidate, plain, settings, ctx.scaled(0.78, 0.8))
            final_size = file_size(plain)
            if final_size >= in_size:
                return _kept_original(result, in_size, final_size, protect, target_bytes, warnings, t0)
            stages.append({"name": "final", "size": final_size})
            target_info["achieved"] = final_size
            if target_bytes is not None:
                target_info["met"] = final_size <= target_bytes

            # ---- 5. verify -------------------------------------------------------------------
            ctx.stage("Verifying quality", 0.8)
            from zerofigure.validation.verify import verify_documents
            checks = verify_documents(src, plain, mode=mode, level=level, ctx=ctx.scaled(0.8, 0.97),
                                      password=password, expect_lossless=not lossy,
                                      options={"strip_metadata": settings.strip_metadata})
            result.checks = checks
            fails = [c for c in checks if c.status == FAIL]
            if fails:
                result.status = FAILED
                details["error_code"] = "verification_failed"
                result.message = (f"Quality verification failed — {fails[0].name}: {fails[0].detail} "
                                  "The output was discarded; the original file is unchanged.")
                result.warnings = warnings
                result.duration = round(time.perf_counter() - t0, 3)
                return result
            for c in checks:
                if c.status == WARN:
                    warnings.append(f"{c.name}: {c.detail}")

            # ---- 6. protect ------------------------------------------------------------------
            if protect:
                ctx.stage("Applying protection", 0.97)
                _protect(plain, str(ao.tmp), protect)
                result.checks.append(Check("Protection", "pass", "Output encrypted with AES-256 and re-opened "
                                                                  "with the password."))
            ctx.check()
            final_path = ao.commit()

        out_size = file_size(final_path)
        result.outputs = [OutputFile(str(final_path), out_size, "Compressed PDF",
                                     _page_count(str(final_path)) if not protect else None)]
        if protect and result.outputs[0].pages is None:
            try:
                from zerofigure.utils.pdfio import open_pdf
                d = open_pdf(final_path, protect.get("user_password") or None, validate=False)
                result.outputs[0].pages = d.page_count
                d.close()
            except Exception:
                pass
        result.output_size = out_size
        result.warnings = warnings
        msg = _reduction_message(in_size, out_size)
        if protect:
            msg += " and protected"
        caveats = struct.input_damaged or any(c.status == WARN for c in result.checks)
        if mode == "target" and target_bytes is not None:
            if target_info.get("met"):
                result.status = WARNING if caveats else SUCCESS
                result.message = f"{msg}; target {human_size(target_bytes)} met."
            else:
                result.status = WARNING
                result.message = f"{msg}; target {human_size(target_bytes)} not reached — {target_info['reason']}"
        else:
            result.status = WARNING if caveats else SUCCESS
            result.message = msg + "."
        result.duration = round(time.perf_counter() - t0, 3)
        return result
    except pikepdf.PdfError as exc:
        # Structural problems surfacing during processing (damaged input) → clean user-facing failure.
        text = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
        text = text.rsplit("): ", 1)[-1].rsplit(".pdf: ", 1)[-1][:160]  # drop internal temp paths
        raise OperationError(f"The PDF could not be processed because it is damaged ({text}).", code="damaged",
                             hint="Try Repair PDF first.")
    finally:
        for t in temps:
            _remove(t)


def _kept_original(result: OperationResult, in_size: int, cand_size: int, protect: Any,
                   target_bytes: int | None, warnings: list[str], t0: float) -> OperationResult:
    result.status = KEPT_ORIGINAL
    result.details["original_kept"] = True
    result.details["lossy"] = False
    result.output_size = in_size
    result.outputs = []
    tgt = result.details.get("target") or {}
    tgt["achieved"] = in_size
    if target_bytes is not None:
        tgt["met"] = in_size <= target_bytes
        if not tgt["met"] and not tgt.get("reason"):
            tgt["reason"] = "The document could not be made smaller."
    msg = (f"No reduction possible — the original ({human_size(in_size)}) is already as small as this mode "
           f"allows (best result {human_size(cand_size)}), so it was kept and no new file was written.")
    if protect and not result.details.get("encryption_preserved"):
        msg += " Use Protect PDF to encrypt the original."
    if target_bytes is not None and not tgt.get("met"):
        msg += f" Target {human_size(target_bytes)} not reached: {tgt.get('reason', '')}"
    result.message = msg
    result.warnings = warnings
    result.duration = round(time.perf_counter() - t0, 3)
    return result


def _preserve_protection(src: str, password: str | None) -> tuple[dict, str]:
    """Protection settings that reproduce the input's protection on the compressed copy.

    * Permissions (print/copy/modify/...) are always carried over — compression never lifts
      usage restrictions.
    * When the document needs a password to open, the copy opens with the same password.
    * The original owner password is reused when the user supplied it; otherwise a random owner
      password is generated (so restrictions stay in force) and the user is told so.
    """
    import secrets

    import pikepdf

    from zerofigure.utils.pdfio import open_pike
    with open_pike(src, password) as pdf:
        allow = pdf.allow
        owner_matched = bool(getattr(pdf, "owner_password_matched", False))
        user_matched = bool(getattr(pdf, "user_password_matched", False))
    needs_open_pw = True
    try:
        pikepdf.open(long_path(src)).close()
        needs_open_pw = False
    except pikepdf.PasswordError:
        needs_open_pw = True
    except Exception:
        needs_open_pw = bool(password)
    perms = {"print": bool(allow.print_lowres), "print_high": bool(allow.print_highres), "copy": bool(allow.extract),
             "modify": bool(allow.modify_other), "annotate": bool(allow.modify_annotation),
             "forms": bool(allow.modify_form), "assemble": bool(allow.modify_assembly),
             "accessibility": bool(allow.accessibility)}
    notes = []
    user_pw = ""
    if needs_open_pw:
        user_pw = password or ""
        if owner_matched and not user_matched:
            notes.append("The compressed copy opens with the password you entered.")
    owner_pw = password if (password and owner_matched) else secrets.token_urlsafe(24)
    if not (password and owner_matched) and not all(perms.values()):
        notes.append("The original's usage restrictions were preserved. Its owner password was not provided, so the "
                     "copy uses a new random owner password; the restrictions cannot be lifted on the copy.")
    notes.insert(0, "Encryption was preserved (re-applied as AES-256).")
    return {"user_password": user_pw, "owner_password": owner_pw, "permissions": perms}, " ".join(notes)


def _protect(src: str, dst: str, protect: dict) -> None:
    try:
        from zerofigure.encryption.protect import apply_protection
    except ImportError:
        raise OperationError("Protection is not available in this build.", code="protect_unavailable")
    apply_protection(src, dst, str(protect.get("user_password") or ""), str(protect.get("owner_password") or ""),
                     dict(protect.get("permissions") or {}))
    if not os.path.exists(long_path(dst)) or file_size(dst) == 0:
        raise OperationError("Protection did not produce an output file.", code="protect_failed")


def task_compress(params: dict, ctx: TaskContext) -> dict:
    return compress_file(params, ctx).to_dict()


def task_analyze(params: dict, ctx: TaskContext) -> dict:
    from zerofigure.compression.estimate import analyze
    return analyze(params, ctx).to_dict()


__all__ = ["compress_file", "task_compress", "task_analyze"]
