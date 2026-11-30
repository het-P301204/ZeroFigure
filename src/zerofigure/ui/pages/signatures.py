"""Digital signatures: sign with a PKCS#12 certificate, verify existing signatures."""
from __future__ import annotations

import os

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFileDialog, QGridLayout, QHBoxLayout, QScrollArea, QStackedWidget, QVBoxLayout, QWidget

from zerofigure.app.context import ctx
from zerofigure.components.cards import Card, IconTile, SettingRow
from zerofigure.components.controls import Badge, Button, SegmentedControl, Text, Toggle
from zerofigure.components.feedback import EmptyState, InlineAlert, Modal
from zerofigure.components.files import PDF_EXT, DropZone
from zerofigure.components.inputs import ComboBox, Field, LineEdit, PasswordField, SpinBox
from zerofigure.components.tabs import Tabs
from zerofigure.motion.graphics import MotionGraphic
from zerofigure.ui.pages.base import Page, SectionCard, ToolPage
from zerofigure.workers.jobs import Task

POSITIONS = [("Bottom right", "br"), ("Bottom left", "bl"), ("Top right", "tr"), ("Top left", "tl"), ("Bottom center", "bc")]


class SignTool(ToolPage):
    key = "signatures"
    op_kind = "signature"
    multiple = False
    modifies = False      # signing appends an incremental revision; existing signatures stay valid
    run_label = "Sign"
    run_icon = "signature"
    headline_ok = "Document signed"
    embedded = True

    def build_options(self) -> None:
        c = SectionCard("Certificate", "PKCS#12 (.p12/.pfx) file with your private key.", icon="certificate")
        row = QHBoxLayout()
        self.cert = LineEdit(ctx().settings.get("remember_cert_path", ""), "No certificate selected")
        self.cert.setReadOnly(True)
        pick = Button("Choose…", "folder", "secondary")
        pick.clicked.connect(self._pick)
        row.addWidget(self.cert, 1)
        row.addWidget(pick)
        c.add(layout=row)
        self.cert_pw = PasswordField("Certificate password")
        c.add(Field("Certificate password", self.cert_pw))
        self.cert_info = Text("", "caption", "text_2", wrap=True, selectable=True)
        self.cert_info.setVisible(False)       # no reserved gap until there is something to show
        c.add(self.cert_info)
        self.cert_pw.edit.editingFinished.connect(self._load_info)
        gen = Button("Create a test certificate…", "sparkle", "ghost", small=True)
        gen.clicked.connect(self._create_cert)
        c.add(gen)
        self.opts.addWidget(c)
        d = SectionCard("Signature details", icon="pen")
        self.reason = LineEdit("I approve this document", "Reason")
        self.location = LineEdit("", "Location")
        self.contact = LineEdit("", "Contact")
        self.field = LineEdit("Signature1", "Field name")
        for label, w in (("Reason", self.reason), ("Location", self.location), ("Contact", self.contact),
                         ("Signature field name", self.field)):
            d.add(Field(label, w))
        self.opts.addWidget(d)
        a = SectionCard("Appearance", icon="eye")
        self.visible = Toggle(True)
        a.add(SettingRow("Visible signature", "Show a signature box on the page.", self.visible))
        self.page_sel = SegmentedControl(["First page", "Last page"], small=True, expand=True, current=1)
        a.add(self.page_sel)
        self.pos = ComboBox([t for t, _ in POSITIONS], data=[d for _, d in POSITIONS])
        a.add(Field("Position", self.pos))
        self.text = LineEdit("", "Default: signer name and date")
        a.add(Field("Text", self.text))
        self.show_date = Toggle(True)
        a.add(SettingRow("Include signing date", "", self.show_date))
        self.opts.addWidget(a)
        self.opts.addWidget(InlineAlert("Signing preserves existing signatures",
                                        "The signature is added as an incremental update, so earlier signatures remain "
                                        "verifiable. Any later modification by other tools will invalidate it.", "info"))

    def _pick(self) -> None:
        f, _ = QFileDialog.getOpenFileName(self.window(), "Choose certificate", "", "Certificates (*.p12 *.pfx)")
        if f:
            self.cert.setText(f)
            self._load_info()

    def _load_info(self) -> None:
        path, pw = self.cert.text(), self.cert_pw.text()
        if not path or not pw:
            self.cert_info.setText("")
            self.cert_info.setVisible(False)
            return
        try:
            from zerofigure.signatures.certs import load_p12_info
            info = load_p12_info(path, pw)
            self.cert_info.setText(f"Subject: {info.get('subject')}\nIssuer: {info.get('issuer')}\n"
                                   f"Valid: {info.get('not_before')} → {info.get('not_after')}")
            self.cert_info.set_tone("text_2")
            self.cert_info.setVisible(True)
        except Exception as exc:
            msg = getattr(exc, "message", None) or "The certificate could not be opened with this password."
            self.cert_info.setText(msg)
            self.cert_info.set_tone("error")
            self.cert_info.setVisible(True)

    def _create_cert(self) -> None:
        body = QWidget()
        bl = QVBoxLayout(body)
        bl.setContentsMargins(0, 0, 0, 0)
        name = LineEdit("ZeroFigure Test Signer", "Common name")
        pw = PasswordField("Password for the new certificate", strength=True)
        days = SpinBox(1, 3650, 365, suffix=" days")
        bl.addWidget(Field("Name", name))
        bl.addWidget(Field("Password", pw))
        bl.addWidget(Field("Validity", days))
        bl.addWidget(InlineAlert("Self-signed certificates are for testing",
                                 "Readers will show such signatures as 'integrity OK, signer not trusted'.", "warning"))
        m = Modal(self.window(), "Create a test certificate", body, icon="certificate",
                  buttons=[("Cancel", "ghost", "reject"), ("Create…", "primary", "accept")])

        def done(role: str):
            if role != "accept":
                return
            if len(pw.text()) < 4:
                ctx().toast("Password too short", "Use at least 4 characters.", "warning")
                return
            f, _ = QFileDialog.getSaveFileName(self.window(), "Save certificate", os.path.expanduser("~/test_certificate.p12"),
                                               "PKCS#12 (*.p12)")
            if not f:
                return
            try:
                from zerofigure.signatures.certs import create_self_signed_p12
                create_self_signed_p12(f, name.text().strip() or "ZeroFigure Test Signer", pw.text(), days.value())
                self.cert.setText(f)
                self.cert_pw.setText(pw.text())
                self._load_info()
                ctx().toast("Test certificate created", os.path.basename(f), "success")
            except Exception as exc:
                ctx().toast("Could not create certificate", getattr(exc, "message", str(exc))[:200], "error")
        m.finished.connect(done)
        m.open()

    def validate(self) -> str | None:
        if not self.cert.text():
            return "Choose a certificate (.p12/.pfx)."
        if not self.cert_pw.text():
            return "Enter the certificate password."
        return None

    def make_tasks(self):
        f = self.files()[0]
        info = self.info_for(f)
        sizes = info.get("page_sizes") or [(595, 842)]
        page = 0 if self.page_sel.current() == 0 else -1
        pw_, ph = sizes[0] if page == 0 else sizes[-1]
        bw, bh, m = 200, 64, 36
        pos = self.pos.currentData()
        x0 = {"br": pw_ - m - bw, "bl": m, "tr": pw_ - m - bw, "tl": m, "bc": (pw_ - bw) / 2}[pos]
        y0 = {"br": ph - m - bh, "bl": ph - m - bh, "tr": m, "tl": m, "bc": ph - m - bh}[pos]
        out = ctx().output_path(f, "sign", out_dir=self.out_picker.resolve(f))
        params = {"input": f, "output": out, "p12_path": self.cert.text(), "p12_password": self.cert_pw.text(),
                  "field_name": self.field.text().strip() or "Signature1", "reason": self.reason.text(),
                  "location": self.location.text(), "contact": self.contact.text(),
                  "appearance": {"visible": self.visible.isChecked(), "page": page, "rect": [x0, y0, x0 + bw, y0 + bh],
                                 "text": self.text.text().strip() or None, "show_date": self.show_date.isChecked(),
                                 "image_path": None}}
        pw = ctx().password_for(f)
        if pw:
            params["password"] = pw
        ctx().settings.set("remember_cert_path", self.cert.text())
        return [self.task("sign", params, f)]

    def on_job_finished(self, job) -> None:
        self.cert_pw.clear()


class VerifyTool(QWidget):
    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(18)
        left = Card(padding=14)
        self.drop = DropZone(left, exts=PDF_EXT, multiple=False, folders=False, title="Drop a signed PDF",
                             subtitle="or click to browse")
        self.drop.files_dropped.connect(lambda f: self.verify(f[0]))
        left.lay.addWidget(self.drop, 1)
        self.graphic = MotionGraphic("signature", left, size=170)
        self.graphic.setVisible(False)
        left.lay.addWidget(self.graphic, 0, Qt.AlignmentFlag.AlignHCenter)
        self.status = Text("", "body", "text_2", wrap=True)
        left.lay.addWidget(self.status)
        lay.addWidget(left, 2)
        sa = QScrollArea()
        sa.setWidgetResizable(True)
        inner = QWidget()
        self.results = QVBoxLayout(inner)
        self.results.setContentsMargins(0, 0, 8, 0)
        self.results.setSpacing(12)
        self.results.addWidget(EmptyState("No document verified yet", "Signature integrity and certificate details "
                                          "appear here. Validation is offline: no revocation servers are contacted.",
                                          "documents"))
        self.results.addStretch(1)
        sa.setWidget(inner)
        lay.addWidget(sa, 3)

    def verify(self, path: str) -> None:
        self.drop.set_compact(True)
        self.graphic.setVisible(True)
        self.graphic.running(None)
        self.status.setText(f"Verifying {os.path.basename(path)}…")
        params = {"input": path}
        pw = ctx().password_for(path)
        if pw:
            params["password"] = pw
        job = ctx().jobs.submit("Verify signatures", "signatures", [Task("verify_signatures", params,
                                                                         os.path.basename(path), input_path=path)])
        job.finished.connect(lambda: self._show(job, path))

    def _show(self, job, path: str) -> None:
        while self.results.count():
            w = self.results.takeAt(0).widget()
            if w:
                w.deleteLater()
        r = job.tasks[0].result or {}
        if r.get("status") not in ("success", "warning"):
            self.graphic.fail()
            self.status.setText(r.get("message") or "Verification failed.")
            self.results.addStretch(1)
            return
        sigs = (r.get("details") or {}).get("signatures") or []
        if not sigs:
            self.graphic.reset()
            self.graphic.setVisible(False)
            self.status.setText(f"{os.path.basename(path)} contains no digital signatures.")
            self.results.addWidget(EmptyState("No signatures found", "This document is not digitally signed.", "search"))
            self.results.addStretch(1)
            return
        all_ok = all(s.get("intact") and s.get("valid") for s in sigs)
        (self.graphic.succeed if all_ok else self.graphic.fail)()
        self.status.setText(f"{len(sigs)} signature(s) in {os.path.basename(path)}")
        for s in sigs:
            self.results.addWidget(self._card(s))
        for w in r.get("warnings") or []:
            self.results.addWidget(InlineAlert(w, "", "warning"))
        self.results.addStretch(1)

    def _card(self, s: dict) -> Card:
        c = Card(padding=16)
        head = QHBoxLayout()
        ok = s.get("intact") and s.get("valid")
        head.addWidget(IconTile("shield-check" if ok else "warning", c, 36, "accent" if ok else "error"))
        tl = QVBoxLayout()
        tl.setSpacing(2)
        tl.addWidget(Text(s.get("signer") or "Unknown signer", "body_medium", "text"))
        tl.addWidget(Text(f"Field {s.get('field', '?')} · signed {s.get('signing_time') or 'time not stated'}", "caption", "text_2"))
        head.addLayout(tl, 1)
        badges = QVBoxLayout()
        badges.addWidget(Badge("Integrity OK" if s.get("intact") else "Modified / broken", "success" if s.get("intact") else "error"))
        badges.addWidget(Badge("Trusted signer" if s.get("trusted") else "Signer not trusted",
                               "success" if s.get("trusted") else "warning"))
        head.addLayout(badges)
        c.lay.addLayout(head)
        g = QGridLayout()
        g.setHorizontalSpacing(14)
        g.setVerticalSpacing(4)
        cert = s.get("certificate") or {}
        cov = {"entire_file": "Entire file", "entire_revision": "Entire revision (later changes exist)",
               "partial": "Partial"}.get(s.get("coverage"), s.get("coverage") or "—")
        rows = [("Coverage", cov), ("Modified after signing", "Yes" if s.get("modified_after") else "No"),
                ("Reason", s.get("reason") or "—"), ("Location", s.get("location") or "—"),
                ("Subject", cert.get("subject", "—")), ("Issuer", cert.get("issuer", "—")),
                ("Valid", f"{cert.get('not_before', '?')} → {cert.get('not_after', '?')}"),
                ("Serial", str(cert.get("serial", "—"))), ("SHA-256", cert.get("sha256", "—")),
                ("Self-signed", "Yes" if cert.get("self_signed") else "No")]
        for i, (k, v) in enumerate(rows):
            g.addWidget(Text(k, "caption", "text_3"), i, 0, Qt.AlignmentFlag.AlignTop)
            g.addWidget(Text(str(v), "caption", "text", wrap=True, selectable=True), i, 1)
        g.setColumnStretch(1, 1)
        c.lay.addLayout(g)
        for w in s.get("warnings") or []:
            c.lay.addWidget(InlineAlert(w, "", "warning"))
        return c


class SignaturesPage(Page):
    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent, "Digital Signatures", "Sign with a certificate and verify signatures — offline.",
                         "signature")
        self.tabs = Tabs()
        self.sign = SignTool()
        self.verify = VerifyTool()
        self.tabs.add("Sign", self.sign)
        self.tabs.add("Verify", self.verify)
        self.body_layout.addWidget(self.tabs, 1)

    def browse(self) -> None:
        (self.sign.browse if self.tabs.bar.current() == 0 else self.verify.drop.browse)()

    def accept_files(self, paths: list[str]) -> None:
        if self.tabs.bar.current() == 1 and paths:
            self.verify.verify(paths[0])
        else:
            self.sign.accept_files(paths)


QStackedWidget  # noqa
