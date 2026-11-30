# Third-party notices

ZeroFigure is licensed under the **GNU Affero General Public License v3.0 or later** (see `LICENSE`).
It builds on the components below. Full licence texts are shipped in the `licenses` folder of every
distribution (`licenses/python/<package>` for Python packages, `licenses/*.txt` for the common texts).

| Component | Version | Licence | Use in ZeroFigure |
|---|---|---|---|
| MuPDF / PyMuPDF | 1.28.6 / 2.2 | AGPL-3.0 (or Artifex commercial) | Rendering, image optimisation, redaction, text, OCR text layer |
| QPDF / pikepdf | 12.4.2 / 10.18.3 | Apache-2.0 / MPL-2.0 | Structural (lossless) optimisation, encryption, repair, PDF/A |
| Qt / PySide6 (Essentials) | 6.12.0 | LGPL-3.0 | User interface (dynamically linked; replaceable DLLs in `_internal\PySide6`) |
| shiboken6 | 6.12.0 | LGPL-3.0 | Qt bindings runtime |
| pyHanko / pyhanko-certvalidator | 0.38.2 / 0.33.0 | MIT | Digital signatures and signature validation |
| cryptography | 50.0.2 | Apache-2.0 OR BSD-3-Clause | Certificates, PKCS#12 |
| asn1crypto, oscrypto | 1.5.1 / 1.3.0 | MIT | ASN.1 / crypto helpers for pyHanko |
| NumPy | 2.5.5 | BSD-3-Clause (+ bundled BSD/MIT/Zlib components) | SSIM quality verification, image preprocessing |
| Pillow | 13.0.0 | MIT-CMU (HPND) | Image encoding and decoding |
| lxml | 6.2.1 | BSD-3-Clause | XMP metadata handling (pikepdf) |
| certifi | 2026.11.20 | MPL-2.0 | Root certificate bundle (trust anchors; no network use) |
| tzdata, tzlocal, uritools, cffi, pycparser, psutil | see `licenses/python/INDEX.txt` | Apache-2.0 / MIT / MIT / MIT-0 / BSD-3 / BSD-3 | Support libraries |
| Tesseract OCR (UB Mannheim build) | 5.4.0 | Apache-2.0 | Offline text recognition (`tesseract` folder) |
| Leptonica, libpng, zlib, libjpeg-turbo, libtiff, libwebp, OpenJPEG, giflib, libarchive, lz4, zstd, xz, bzip2, expat, libdeflate, LERC | bundled with Tesseract | BSD / MIT / Zlib / libpng / public-domain style licences | Image I/O for Tesseract |
| OpenSSL libcrypto | 3.x (bundled with Tesseract) | Apache-2.0 | Dependency of libarchive |
| libiconv | bundled with Tesseract | LGPL-2.1 (`licenses/LGPL-2.1.txt`) | Character conversion for Tesseract |
| JBIG-KIT (libjbig) | bundled with Tesseract | GPL-2.0-or-later (`licenses/GPL-3.0.txt`) | JBIG image decoding in libtiff |
| GCC runtime (libstdc++, libgcc), winpthreads | bundled with Tesseract | GPL-3.0 with GCC Runtime Library Exception / MIT+BSD | C++ runtime for Tesseract |
| Python | 3.13 | PSF License | Runtime (embedded by PyInstaller) |
| PyInstaller bootloader | 6.22.3 | GPL-2.0-or-later with bootloader exception | Executable packaging |
| Segoe UI Variable / Cascadia Mono | system fonts | Microsoft (not redistributed) | Typography — used from Windows, not bundled |

## Why AGPL-3.0

PyMuPDF/MuPDF are available under the AGPL-3.0. Distributing ZeroFigure with them therefore requires
ZeroFigure to be distributed under compatible terms: the complete corresponding source code is part of
every release (`ZeroFigure-source` / the project repository). Organisations that need a proprietary
redistribution must obtain a commercial MuPDF licence from Artifex or replace the rendering engine.

## Qt (LGPL-3.0)

Qt is used as a dynamically linked library through PySide6. You may replace the Qt DLLs in the
installation folder with your own compatible build. Qt source code is available from
https://download.qt.io/ and https://code.qt.io/.

## Not included

ZeroFigure does **not** bundle Ghostscript, LibreOffice or veraPDF. If LibreOffice (Office → PDF) or
veraPDF (PDF/A validation) are installed on the computer, ZeroFigure detects and calls them locally;
they keep their own licences.
