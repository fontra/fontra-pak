# Fontra Pak

Fontra Pak is a cross-platform, standalone, bundled [Fontra](https://github.com/fontra/fontra) application for desktop use.

## Download

Binaries for macOS 11 and later, Windows 10 (version 1809 or later), and Ubuntu 22.04 or later (x86_64) can be [downloaded under releases](https://github.com/fontra/fontra-pak/releases/latest).

For Linux, there are more options, such as `flatpak` and `snap`: https://docs.fontra.xyz/how-tos/installation/installing-fontra-pak-linux/

## Platform requirements and Qt versions

The Qt pins in `requirements.txt` intentionally differ by platform:

| Build target | PyQt6 / Qt version | Minimum platform | Reason |
|---|---|---|---|
| macOS universal2 | PyQt6 6.7.1 / Qt 6.7.3 | macOS 11 | Qt 6.7 supports macOS 11. Qt 6.8 requires macOS 12, so macOS stays on Qt 6.7 to retain macOS 11 compatibility. |
| Linux x86_64 | PyQt6 6.8.1 / Qt 6.8.2 | Ubuntu 22.04 | Qt 6.8 added a GNOME-style Wayland window decoration. Qt 6.7 showed a missing GNOME titlebar in our native-Wayland testing (see #278). |
| Windows | PyQt6 6.8.1 / Qt 6.8.2 | Windows 10, version 1809 | Qt 6.8 supports Windows 10 version 1809 and later. |

The shipped macOS universal2 application (2026.10.2) was inspected at the Mach-O level. Its highest deployment target (`LC_BUILD_VERSION` / `LC_VERSION_MIN_MACOSX`) is 11.0.0. The PyQt wheel tags alone are not a reliable way to determine Qt's actual macOS minimum; use the documentation for the pinned Qt version and verify the built application.

The Linux application is built on Ubuntu 22.04 x86_64. Although the Qt 6.8.2 x86_64 wheel is tagged `manylinux_2_28` (glibc 2.28 or newer), the packaged application is built against the Ubuntu 22.04 environment (glibc 2.35). Ubuntu 22.04 is therefore the documented baseline for the bundled Linux build.

`PyQt6-sip` is shared across macOS, Linux and Windows. Version 13.13.1 requires Python 3.10 or newer and publishes wheels for CPython 3.10 through 3.15. The build workflow currently uses Python 3.13.

When changing these pins, update this section and the download minimums together. Check the versioned Qt documentation for the pinned Qt release, not the unversioned documentation for the newest Qt release:

- [Qt 6.7 supported platforms](https://doc.qt.io/archives/qt-6.7/supported-platforms.html)
- [Qt 6.8 supported platforms](https://doc.qt.io/qt-6.8/supported-platforms.html)
- [What's new in Qt 6.8](https://doc.qt.io/qt-6.8/whatsnew68.html)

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
