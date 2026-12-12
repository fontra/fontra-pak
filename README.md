<a href="https://fontra.xyz"><img src="icon/FontraIcon.svg" height="100px" width="100px" alt="Fontra"></a>

# Fontra Pak

### A standalone font editor for the desktop

[Website](https://fontra.xyz) •
[Documentation](https://docs.fontra.xyz) •
[Blog](https://blog.fontra.xyz) •
[Releases](https://github.com/fontra/fontra-pak/releases/latest) •
[Bug tracker](https://github.com/fontra/fontra-pak/issues) •
[Discord](https://discord.gg/SeZWugEYzd) •
[Fontra](https://github.com/fontra/fontra)

[![Release](https://img.shields.io/github/release/fontra/fontra-pak.svg)](https://github.com/fontra/fontra-pak/releases/latest)

Fontra Pak is a cross-platform, standalone, bundled [Fontra](https://github.com/fontra/fontra) font editor for desktop use.

## Download

Binaries for macOS 11 and later, Windows 10 (version 1809 or later), and Ubuntu 22.04 or later (x86_64) can be [downloaded under releases](https://github.com/fontra/fontra-pak/releases/latest).

For Linux, there are more options, such as `flatpak` and `snap`: https://docs.fontra.xyz/how-tos/installation/installing-fontra-pak-linux/

## Run locally from source

To run the main program directly, set up a Python 3.11 (or higher) virtual environment, install the requirements from `requirements.txt`, then run:

    python FontraPakMain.py

## Native Linux installation

Fontra Pak can also be run directly from its Python environment on Linux.

This avoids the self-contained PyInstaller bundle and uses the libraries provided by the host system, including the host Qt, Wayland/X11, fontconfig and graphics stack.

To install for the current user:

    ./linux/install.sh

The default installation prefix is `~/.local`.

The launcher is installed as:

    ~/.local/bin/fontrapak

A desktop entry is also installed for the graphical desktop environment.

To uninstall:

    ./linux/uninstall.sh

## Build a self-contained application locally

To build a self-contained application, set up a Python 3.11 (or higher) virtual environment, install the requirements from `requirements.txt` and `requirements-dev.txt`, then run:

    pyinstaller FontraPak.spec -y

## How it works

Drop a font file onto application icon, or launch the application, and drop a font file onto the drop area or use the "Open File..." button to choose one. Or use the "New font..." button to create a new font.

https://github.com/fontra/fontra-pak/assets/4246121/a4e8054e-995a-4bcc-ac64-5c8a0ea415aa

## Qt versions and platform requirements

The Qt pins in `requirements.txt` intentionally differ by platform:

| Build target | PyQt6 / Qt version | Minimum platform | Reason |
|---|---|---|---|
| macOS universal2 | PyQt6 6.7.1 / Qt 6.7.3 | macOS 11 | Qt 6.8 requires macOS 12, so macOS stays on Qt 6.7 to keep macOS 11 support. |
| Linux x86_64 | PyQt6 6.8.1 / Qt 6.8.2 | Ubuntu 22.04 | Qt 6.8 added a GNOME-style Wayland window decoration. With Qt 6.7 the GNOME titlebar was missing (see #278). The app is built on Ubuntu 22.04. |
| Windows | PyQt6 6.8.1 / Qt 6.8.2 | Windows 10, version 1809 | Minimum for Qt 6.8. |

The macOS minimum was checked on the shipped app (2026.10.2): the highest deployment target in its Mach-O files is 11.0.0. PyQt wheel tags are not a reliable guide to Qt's real macOS minimum.

When changing these pins, update this section and the download minimums together. Use the documentation for the pinned Qt version, not the newest one:

- [Qt 6.7 supported platforms](https://doc.qt.io/archives/qt-6.7/supported-platforms.html)
- [Qt 6.8 supported platforms](https://doc.qt.io/qt-6.8/supported-platforms.html)
- [What's new in Qt 6.8](https://doc.qt.io/qt-6.8/whatsnew68.html)
