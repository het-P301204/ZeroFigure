ZeroFigure for Linux - Less Size. Same Substance.
Private, offline PDF tools. Nothing is uploaded. Made by Het.

Tested on Kali Linux (rolling) and Ubuntu 22.04, x86_64. Other current distributions with glibc 2.35 or
newer (Debian 12+, Ubuntu 22.04+, Linux Mint 21+, Fedora 36+) should work too.

OPTION 1 - .deb package (Kali, Debian, Ubuntu, Mint)
    sudo apt install ./zerofigure_<version>_amd64.deb
  Remove with: sudo apt remove zerofigure

OPTION 2 - this folder (any distribution, no root needed)
    ./install.sh          installs into ~/.local (menu entry + 'zerofigure' command)
    ./uninstall.sh        removes it again
  Or run it without installing:
    ./ZeroFigure/ZeroFigure

OCR (optional):   sudo apt install tesseract-ocr        (other languages: tesseract-ocr-deu, ...)
Office to PDF:    sudo apt install libreoffice           (optional)
Old or slow PC:   Settings -> Performance -> Lite mode   (switched on automatically below 6 GB RAM)

If the window does not open on a minimal system, install the Qt runtime libraries:
    sudo apt install libxcb-cursor0 libxkbcommon-x11-0 libegl1 libgl1 libfontconfig1

Settings, history and logs:  ~/.local/share/ZeroFigure
Licence: GNU AGPL-3.0 (LICENSE.txt). Privacy policy and terms: PRIVACY_POLICY.md, TERMS_OF_USE.md.
