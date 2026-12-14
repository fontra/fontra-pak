import asyncio
import hashlib
import json
import logging
import multiprocessing
import os
import pathlib
import secrets
import signal
import sys
import tempfile
import threading
import traceback
import webbrowser
from contextlib import aclosing
from dataclasses import dataclass
from datetime import datetime
from random import uniform
from urllib.parse import quote, urlencode
from urllib.request import urlopen

import certifi
import psutil
from fontra import __version__ as fontraVersion
from fontra.backends import getFileSystemBackend, newFileSystemBackend
from fontra.backends.copy import copyFont
from fontra.backends.populate import createNewFontAndPopulate
from fontra.core.classes import DiscreteFontAxis
from fontra.core.server import FontraServer, findFreeTCPPort
from fontra.core.urlfragment import dumpURLFragment
from fontra.filesystem.projectmanager import FileSystemProjectManager, fileExtensions
from fontTools.ttLib.woff2 import compress as woff2Compress
from PyQt6.QtCore import (
    QEvent,
    QFileInfo,
    QObject,
    QPoint,
    QSettings,
    QSize,
    Qt,
    QTimer,
    pyqtSignal,
    qFormatLogMessage,
    qInstallMessageHandler,
)
from PyQt6.QtGui import QAction, QIcon, QKeySequence, QTextCursor
from PyQt6.QtNetwork import QLocalServer, QLocalSocket
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialog,
    QFileDialog,
    QFileIconProvider,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressDialog,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

fileTypes = [
    # name, extension
    ("Fontra", "fontra"),
    ("Designspace", "designspace"),
    ("Unified Font Object", "ufo"),
    ("RoboCJK", "rcjk"),
]

fileTypesMapping = {
    f"{name} (*.{extension})": f".{extension}" for name, extension in fileTypes
}

fileTypesMappingForNewFont = {
    key: value for key, value in fileTypesMapping.items() if "rcjk" not in value
}

exportFileTypes = [
    # name, extension
    ("TrueType", "ttf"),
    ("OpenType", "otf"),
    ("Webfont", "woff2"),
] + fileTypes

exportFileTypesMapping = {
    f"{name} (*.{extension})": f".{extension}" for name, extension in exportFileTypes
}

exportExtensionMapping = {v: k for k, v in exportFileTypesMapping.items()}

openFontFilter = f"Fonts ({' '.join(f'*{ext}' for ext in sorted(fileExtensions))})"

changelogURL = "https://fontra.xyz/changelog.html"
docsURL = "https://docs.fontra.xyz"
latestReleasePageURL = "https://github.com/fontra/fontra-pak/releases/latest"


def resourcePath(relativePath):
    # sys._MEIPASS is set inside a PyInstaller bundle
    base = getattr(sys, "_MEIPASS", None)
    base = pathlib.Path(base) if base is not None else pathlib.Path(__file__).parent
    return base / relativePath


def runningAsFlatpak() -> bool:
    # Every Flatpak sandbox bind-mounts this file in, regardless of app ID.
    # More reliable than checking the FLATPAK_ID env var, which can be unset.
    return os.path.exists("/.flatpak-info")


def openURL(url):
    if sys.platform != "linux":
        return webbrowser.open(url)

    # PyInstaller points these at the bundle; xdg-open & co must not see them.
    names = ("LD_LIBRARY_PATH", "QT_PLUGIN_PATH", "QML2_IMPORT_PATH")
    saved = {name: os.environ.pop(name, None) for name in names}
    if saved["LD_LIBRARY_PATH"] is not None and "LD_LIBRARY_PATH_ORIG" in os.environ:
        os.environ["LD_LIBRARY_PATH"] = os.environ["LD_LIBRARY_PATH_ORIG"]
    try:
        return webbrowser.open(url)
    finally:
        for name, value in saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


applicationSettings = QSettings("xyz.fontra", "FontraPak")


class FontraApplication(QApplication):
    fileOpenedSignal = pyqtSignal(str)

    def __init__(self, argv):
        super().__init__(argv)

    def event(self, event):
        """Handle (likely only macOS) FileOpen events."""
        if event.type() == QEvent.Type.FileOpen:
            self.fileOpenedSignal.emit(event.file())
        else:
            return super().event(event)

        return True


def getFontPath(path, fileType, mapping):
    extension = mapping[fileType]
    if not path.endswith(extension):
        path += extension

    return path


def isFontPath(path):
    path = pathlib.Path(path)
    return path.suffix.lower() in fileExtensions and path.exists()


def isFontFolder(info):
    return info.isDir() and isFontPath(info.filePath())


class FontFolderIconProvider(QFileIconProvider):
    """Show font folders as documents rather than as folders"""

    def icon(self, info):
        if isinstance(info, QFileInfo) and isFontFolder(info):
            info = QFileIconProvider.IconType.File
        return super().icon(info)

    def type(self, info):
        return "Font Folder" if isFontFolder(info) else super().type(info)


class OpenFontDialog(QFileDialog):
    # Must outlive the file system models of all Open dialogs
    fontFolderIconProvider = FontFolderIconProvider()

    def __init__(self, parent, folder):
        super().__init__(parent, "Open Font...", folder, openFontFilter)
        if sys.platform != "darwin":
            # The native dialog on macOS can select files and folders. On other
            # platforms, it can select either files or folders, but not both.
            # So we use non-native dialog with a custom icon provider and
            # handle directoryEntered ourselves.
            self.setOption(QFileDialog.Option.DontUseNativeDialog)
            self.setFileMode(QFileDialog.FileMode.ExistingFile)
            self.setIconProvider(self.fontFolderIconProvider)
            self.directoryEntered.connect(self.folderWasEntered)
        self.setOption(QFileDialog.Option.ReadOnly)
        self.fontPaths = []

    def accept(self):
        paths = self.selectedFiles()
        missing = not all(os.path.exists(p) for p in paths)
        onlyFolders = all(os.path.isdir(p) and not isFontPath(p) for p in paths)
        if sys.platform != "darwin" and (missing or onlyFolders):
            super().accept()
        else:
            self.acceptPaths(paths)

    def folderWasEntered(self, path):
        if isFontPath(path):
            self.acceptPaths([path])

    def acceptPaths(self, paths):
        self.fontPaths = paths
        self.done(QDialog.DialogCode.Accepted)


class DropAreaFrame(QFrame):
    doubleClicked = pyqtSignal()

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.doubleClicked.emit()
        super().mouseDoubleClickEvent(event)

    def setDropping(self, dropping):
        self.setProperty("dropping", dropping)
        self.style().unpolish(self)
        self.style().polish(self)
        self.update()


# Keep diagnostic output separate from the main application window.
class DebugWindow(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Fontra Pak Debug")
        self.setMinimumSize(700, 400)

        self.outputView = QPlainTextEdit()
        self.outputView.setReadOnly(True)
        self.outputView.setMaximumBlockCount(10000)

        layout = QVBoxLayout(self)
        layout.addWidget(self.outputView)

    def appendOutput(self, text):
        cursor = self.outputView.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        cursor.insertText(text)
        self.outputView.setTextCursor(cursor)
        self.outputView.ensureCursorVisible()


class FontraMainWidget(QMainWindow):
    def __init__(self, port):
        super().__init__()
        self.port = port
        self.openProjects = set()
        self.preferencesWindow = None
        self.debugWindow = DebugWindow(self)

        menuBar = self.menuBar()

        fileMenu = menuBar.addMenu("&File")
        fileMenu.addAction("New Font...", QKeySequence.StandardKey.New, self.newFont)
        fileMenu.addAction("Open Font...", QKeySequence.StandardKey.Open, self.openFont)
        self.recentMenu = fileMenu.addMenu("Open Recent")
        self.recentMenu.setToolTipsVisible(True)
        self.recentMenu.aboutToShow.connect(self.updateRecentFilesMenu)
        fileMenu.addSeparator()
        fileMenu.addAction(
            "Close",
            QKeySequence.StandardKey.Close,
            lambda: QApplication.focusWindow().close(),
        )
        fileMenu.addSeparator()
        fileMenu.addAction(
            "Preferences...", QKeySequence.StandardKey.Preferences, self.preferences
        ).setMenuRole(QAction.MenuRole.PreferencesRole)
        fileMenu.addSeparator()
        fileMenu.addAction(
            "Quit", QKeySequence.StandardKey.Quit, self.quit
        ).setMenuRole(QAction.MenuRole.QuitRole)

        helpMenu = menuBar.addMenu("&Help")
        helpMenu.addAction("Documentation", lambda: openURL(docsURL))
        helpMenu.addAction("Changelog", lambda: openURL(changelogURL))
        helpMenu.addSeparator()
        helpMenu.addAction("Debug...", self.showDebugWindow)
        helpMenu.addSeparator()
        if sys.platform in {"darwin", "win32", "linux"} and not runningAsFlatpak():
            self.downloadAction = helpMenu.addAction(
                "Download latest Fontra Pak", self.goToLatestDownload
            )
        helpMenu.addAction("About Fontra Pak", self.aboutFontra).setMenuRole(
            QAction.MenuRole.AboutRole
        )

        self.setWindowTitle("Fontra Pak")

        geometry = applicationSettings.value("mainWindowGeometry")
        if geometry is not None:
            self.restoreGeometry(geometry)

        self.setAcceptDrops(True)

        centralWidget = QWidget()
        layout = QVBoxLayout(centralWidget)

        buttonNew = QPushButton("&New Font...")
        buttonNew.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        buttonNew.clicked.connect(self.newFont)

        buttonOpen = QPushButton("&Open Font...")
        buttonOpen.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        buttonOpen.clicked.connect(self.openFont)

        buttonsLayout = QHBoxLayout()
        buttonsLayout.addWidget(buttonNew)
        buttonsLayout.addWidget(buttonOpen)
        buttonsLayout.addStretch()

        if sys.platform in {"darwin", "win32", "linux"} and not runningAsFlatpak():
            self.downloadButton = QPushButton("‼️ A new version is available ‼️")
            self.downloadButton.setSizePolicy(
                QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed
            )
            self.downloadButton.clicked.connect(self.goToLatestDownload)
            self.downloadButton.hide()
            buttonsLayout.addWidget(self.downloadButton)
            if "test-startup" not in sys.argv and "dev" not in fontraVersion:
                # Put the button in checking mode early
                # so the user can't trigger it before msDelay
                self._setCheckingForUpdate(True)
                self.checkForUpdate(1500)

        layout.addLayout(buttonsLayout)

        self.dropAreaFrame = DropAreaFrame()
        self.dropAreaFrame.doubleClicked.connect(self.openFont)
        dropAreaLayout = QVBoxLayout(self.dropAreaFrame)
        dropAreaLayout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        dropAreaTexts = [
            "Drop font files here",
            "or double-click to browse",
            "Your fonts stay on your computer\nand are never uploaded anywhere.",
            "<b>Read and write:</b> .ufo, .designspace, .fontra, .rcjk<br>"
            "<b>Partial read and write:</b> .glyphs, .glyphspackage<br>"
            "<b>Read only:</b> .ttf, .otf, .woff, .woff2, .ttx",
        ]
        dropAreaTextsObjectNames = ["dropAreaTitle", "dropAreaSubtitle", None, None]
        for text, name in zip(dropAreaTexts, dropAreaTextsObjectNames):
            dropAreaText = QLabel(text)
            dropAreaText.setObjectName(name)
            dropAreaLayout.addWidget(dropAreaText)

        layout.addWidget(self.dropAreaFrame, 1)

        readOnlyCheckBox = QCheckBox("Open fonts in read-only mode")
        readOnlyCheckBox.setChecked(
            applicationSettings.value("openFontsInReadOnlyMode", False, type=bool)
        )
        readOnlyCheckBox.toggled.connect(
            lambda s: applicationSettings.setValue("openFontsInReadOnlyMode", s),
        )
        layout.addWidget(readOnlyCheckBox)

        self.sampleTextBox = QPlainTextEdit(
            applicationSettings.value("editorSampleText", ""), self
        )
        self.sampleTextBox.setTabChangesFocus(True)
        self.sampleTextBox.setFixedHeight(50)
        self.sampleTextBox.setPlaceholderText(
            "Enter some text to launch into the editor view,\n"
            + "or leave empty to launch into the font overview"
        )

        self.sampleTextBox.textChanged.connect(
            lambda: applicationSettings.setValue(
                "editorSampleText", self.sampleTextBox.toPlainText()
            )
        )
        layout.addWidget(QLabel("Sample text:"))
        layout.addWidget(self.sampleTextBox)

        self.setCentralWidget(centralWidget)

    def closeEvent(self, event):
        if self.openProjects:
            if self.isMinimized():
                self.showMainWindow()
            response = showMessageDialog(
                "There are still open fonts, are you sure you want to quit?",
                "Quitting Fontra Pak will cause open browser tabs to stop working.",
                buttons=QMessageBox.StandardButton.Close
                | QMessageBox.StandardButton.Cancel,
                defaultButton=QMessageBox.StandardButton.Cancel,
                parent=self,
            )
            if response == QMessageBox.StandardButton.Cancel:
                event.ignore()
                return

        applicationSettings.setValue("mainWindowGeometry", self.saveGeometry())

        QApplication.closeAllWindows()

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.accept()
            self.dropAreaFrame.setDropping(True)
        else:
            event.ignore()

    def dragLeaveEvent(self, event):
        self.dropAreaFrame.setDropping(False)

    def dropEvent(self, event):
        self.dropAreaFrame.setDropping(False)

        files = [u.toLocalFile() for u in event.mimeData().urls()]
        self.openFiles(files)

        event.acceptProposedAction()

    @property
    def activeFolder(self):
        activeFolder = applicationSettings.value(
            "activeFolder", os.path.expanduser("~")
        )
        if not os.path.isdir(activeFolder):
            activeFolder = os.path.expanduser("~")
        return activeFolder

    def newFont(self):
        fontPath, fileType = QFileDialog.getSaveFileName(
            self,
            "New Font...",
            os.path.join(self.activeFolder, "Untitled"),
            ";;".join(fileTypesMappingForNewFont),
        )

        if not fontPath:
            # User cancelled
            return

        fontPath = getFontPath(fontPath, fileType, fileTypesMappingForNewFont)

        applicationSettings.setValue("activeFolder", os.path.dirname(fontPath))

        # Create a new empty project on disk
        try:
            asyncio.run(createNewFontAndPopulate(fontPath))
        except Exception as e:
            showMessageDialog("The new font could not be saved", repr(e), parent=self)
            return

        if os.path.exists(fontPath):
            openFile(fontPath, self.port)

    def openFont(self):
        dialog = OpenFontDialog(self, self.activeFolder)
        paths = dialog.fontPaths if dialog.exec() else []

        fontPaths = self.openFiles(paths)

        if fontPaths:
            applicationSettings.setValue("activeFolder", str(fontPaths[0].parent))

    def openFiles(self, paths):
        fontPaths = self._filterFontPaths(paths)
        for path in fontPaths:
            openFile(path, self.port)
        return fontPaths

    def _filterFontPaths(self, paths):
        fontPaths = [pathlib.Path(p) for p in paths if isFontPath(p)]
        notFonts = [f"“{pathlib.Path(p).name}”" for p in paths if not isFontPath(p)]
        if notFonts:
            self.showMainWindow()
            showMessageDialog(
                "Cannot open " + ", ".join(notFonts),
                "Not a font, or not a supported font format",
                parent=self,
            )
        return fontPaths

    def updateRecentFilesMenu(self):
        self.recentMenu.clear()
        recentFiles = applicationSettings.value("recentFiles", [], type=list)
        recentFiles = [path for path in recentFiles if isFontPath(path)]

        if not recentFiles:
            self.recentMenu.addAction("No recent files").setEnabled(False)
            return

        for path in recentFiles:
            self.recentMenu.addAction(
                pathlib.Path(path).name,
                lambda checked=False, path=path: openFile(path, self.port),
            ).setToolTip(path)

        self.recentMenu.addSeparator()
        self.recentMenu.addAction("Clear recent files", self.clearRecentFiles)

    def clearRecentFiles(self):
        applicationSettings.remove("recentFiles")
        self.updateRecentFilesMenu()

    def preferences(self):
        if self.preferencesWindow is None or not self.preferencesWindow.isVisible():
            self.preferencesWindow = PreferencesWindow()
        self.preferencesWindow.show()
        self.preferencesWindow.activateWindow()
        self.preferencesWindow.raise_()

    def showDebugWindow(self):
        self.debugWindow.show()
        self.debugWindow.raise_()
        self.debugWindow.activateWindow()

    def debugOutput(self, text):
        self.debugWindow.appendOutput(text)

    def quit(self):
        self.close()

    def showMainWindow(self, bringToFront=False):
        self.setWindowState(
            (self.windowState() & ~Qt.WindowState.WindowMinimized)
            | Qt.WindowState.WindowActive
        )
        if bringToFront:
            wFlags = self.windowFlags()
            self.setWindowFlags(wFlags | Qt.WindowType.WindowStaysOnTopHint)
            self.show()
            self.setWindowFlags(wFlags)
        self.show()
        self.raise_()
        self.activateWindow()
        QApplication.processEvents()

    def messageFromServer(self, item):
        action, arguments = item
        handler = getattr(self, action, None)
        if handler is not None:
            handler(*arguments)
        else:
            print("unknown server action:", action)

    def exportAs(self, path, options):
        sourcePath = pathlib.Path(path)
        fileExtension = options["format"]

        self.showMainWindow(True)

        destPath, fileType = QFileDialog.getSaveFileName(
            self,
            "Export font...",
            os.path.join(self.activeFolder, sourcePath.stem),
            exportExtensionMapping["." + fileExtension],
        )

        if not destPath:
            # User cancelled
            return

        destPath = getFontPath(destPath, fileType, exportFileTypesMapping)

        applicationSettings.setValue("activeFolder", os.path.dirname(destPath))

        destPath = pathlib.Path(destPath)

        if sourcePath == destPath:
            showMessageDialog(
                "Cannot export font",
                "The destination file cannot be the same as the source file",
                parent=self,
            )
            return

        self.doExportAs(sourcePath, destPath, fileExtension)

    def doExportAs(self, sourcePath, destPath, fileExtension):
        logFilePath = tempfile.NamedTemporaryFile().name

        exportProcess = multiprocessing.Process(
            target=exportFontToPath,
            args=(sourcePath, destPath, fileExtension, logFilePath),
        )

        def cancelExport():
            assert exportProcess.pid is not None
            os.kill(exportProcess.pid, signal.SIGINT)

        progressDialog = QProgressDialog(
            f"Exporting “{os.path.basename(destPath)}”", "Cancel", 0, 0, self
        )
        progressDialog.canceled.connect(cancelExport)
        progressDialog.setWindowTitle(f"Export as {fileExtension}")
        progressDialog.show()

        exportProcess.start()

        def exportFinished():
            try:
                if progressDialog.wasCanceled():
                    return

                progressDialog.accept()

                if exportProcess.exitcode:
                    with open(logFilePath, encoding="utf-8") as logFile:
                        logData = logFile.read()
                        logLines = logData.splitlines()
                        infoText = (
                            logLines[-1] if logLines else "The reason is not clear."
                        )
                        showMessageDialog(
                            "The font could not be exported",
                            infoText,
                            detailedText=logData,
                            parent=self,
                        )
            finally:
                pathlib.Path(logFilePath).unlink(True)

        def exportProcessJoin():
            exportProcess.join()
            callInMainThread(exportFinished)

        callInNewThread(exportProcessJoin)

    def projectOpened(self, projectIdentifier):
        self.openProjects.add(projectIdentifier)

    def projectClosed(self, projectIdentifier):
        self.openProjects.discard(projectIdentifier)

    def checkForUpdate(self, msDelay):
        QTimer.singleShot(msDelay, lambda: callInNewThread(self._checkForUpdate))

    def _checkForUpdate(self):
        print(f"Checking for update on {datetime.now()}")

        callInMainThread(self._setCheckingForUpdate, True)

        latestVersion, downloadURL = fetchLatestReleaseInfo()
        if downloadURL is not None and latestVersion != fontraVersion:
            callInMainThread(self.downloadButton.show)
        else:
            # Try again in a bit more than a day (3_600_000 ms = 1 hour)
            msDelay = int(uniform(24, 28) * 3_600_000)
            callInMainThread(self.checkForUpdate, msDelay)

        callInMainThread(self._setCheckingForUpdate, False)

    def goToLatestDownload(self):
        QApplication.setOverrideCursor(Qt.CursorShape.BusyCursor)
        self._setCheckingForUpdate(True)
        callInNewThread(self._goToLatestDownload)

    def _goToLatestDownload(self):
        _, downloadURL = fetchLatestReleaseInfo(10)
        callInMainThread(
            openURL,
            downloadURL if downloadURL is not None else latestReleasePageURL,
        )
        callInMainThread(QApplication.restoreOverrideCursor)
        callInMainThread(self._setCheckingForUpdate, False)

    def _setCheckingForUpdate(self, checking):
        self.downloadAction.setEnabled(not checking)
        self.downloadAction.setText(
            "Checking for latest release…" if checking else "Download latest Fontra Pak"
        )
        self.downloadButton.setEnabled(not checking)

    def aboutFontra(self):
        showMessageDialog(
            "Fontra",
            f"Version: {fontraVersion}",
            icon=QMessageBox.Icon.Information,
            buttons=QMessageBox.StandardButton.Ok,
            defaultButton=QMessageBox.StandardButton.Ok,
            parent=self,
        )


class PreferencesWindow(QWidget):
    def __init__(self):
        super().__init__()

        self.setWindowTitle("Fontra Pak Preferences")
        self.setMinimumSize(450, 100)
        self.setMaximumHeight(100)

        pluginsLabel = QLabel("Plugins folder:")

        buttonAskFolder = QPushButton("&Choose...")
        buttonAskFolder.setSizePolicy(
            QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed
        )
        buttonAskFolder.clicked.connect(self.askFolder)

        self.pluginsDirectoryLabel = QLabel(
            applicationSettings.value("plugins-dir", "")
        )
        self.pluginsDirectoryLabel.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )

        pathLayout = QHBoxLayout()
        pathLayout.addWidget(buttonAskFolder)
        pathLayout.addWidget(self.pluginsDirectoryLabel)

        layout = QVBoxLayout(self)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        layout.addWidget(pluginsLabel)
        layout.addLayout(pathLayout)
        layout.addStretch()

        self.resize(applicationSettings.value("prefs-size", QSize(600, 150)))
        self.move(applicationSettings.value("prefs-pos", QPoint(150, 150)))

    def askFolder(self):
        previousPath = applicationSettings.value("plugins-dir", "")
        result = QFileDialog.getExistingDirectory(directory=previousPath)
        if result:
            applicationSettings.setValue("plugins-dir", result)
            self.pluginsDirectoryLabel.setText(result)

    def closeEvent(self, event):
        applicationSettings.setValue("prefs-size", self.size())
        applicationSettings.setValue("prefs-pos", self.pos())


def fetchLatestReleaseInfo(timeout=None) -> tuple[str, str | None]:
    try:
        return _fetchLatestReleaseInfo(timeout)
    except Exception:
        print("Failed to fetch release info")
        traceback.print_exc()

    return "0.0.0", None


def _fetchLatestReleaseInfo(timeout=None) -> tuple[str, str | None]:
    url = "https://api.github.com/repos/fontra/fontra-pak/releases/latest"
    response = urlopen(url, timeout=timeout)
    latestRelease = json.loads(response.read().decode("utf-8"))
    latestVersion = latestRelease["tag_name"]

    assetNamePart = None
    match sys.platform:
        case "darwin":
            assetNamePart = "MacOS"
        case "win32":
            assetNamePart = "Windows-Installer"
        case "linux":
            assetNamePart = "Ubuntu"

    if assetNamePart is None:
        return latestVersion, None

    assetInfos = [
        asset for asset in latestRelease["assets"] if assetNamePart in asset["name"]
    ]

    return latestVersion, assetInfos[0]["browser_download_url"] if assetInfos else None


def exportFontToPath(sourcePath, destPath, fileExtension, logFilePath):
    logFile = open(logFilePath, "w")
    sys.stdout = sys.stderr = logFile

    try:
        asyncio.run(exportFontToPathAsync(sourcePath, destPath, fileExtension))
    finally:
        logFile.flush()


async def exportFontToPathAsync(sourcePath, destPath, fileExtension):
    sourcePath = pathlib.Path(sourcePath)
    destPath = pathlib.Path(destPath)
    if fileExtension == "woff2":
        with tempfile.TemporaryDirectory() as tmpDir:
            tmpTtfPath = pathlib.Path(tmpDir) / (destPath.stem + ".ttf")
            await exportFontToPathAsync(sourcePath, tmpTtfPath, "ttf")
            woff2Compress(str(tmpTtfPath), str(destPath))
        return

    sourceBackend = getFileSystemBackend(sourcePath)

    if fileExtension in {"ttf", "otf"}:
        from fontra.workflow.workflow import Workflow

        continueOnError = False

        # For now, we drop discrete axes, and only export the default
        axes = await sourceBackend.getAxes()
        discreteAxisNames = [
            axis.name for axis in axes.axes if isinstance(axis, DiscreteFontAxis)
        ]

        dropDiscreteAxes = (
            [dict(filter="subset-axes", dropAxisNames=discreteAxisNames)]
            if discreteAxisNames
            else []
        )

        config = dict(
            steps=dropDiscreteAxes
            + [
                dict(filter="decompose-composites", onlyVariableComposites=True),
                dict(filter="propagate-anchors"),
                dict(filter="drop-unreachable-glyphs"),
                dict(
                    output="compile-fontmake",
                    destination=destPath.name,
                    options={"verbose": "DEBUG", "overlaps-backend": "pathops"},
                ),
            ]
        )

        workflow = Workflow(config=config, parentDir=sourcePath.parent)

        async with workflow.endPoints(sourceBackend) as endPoints:
            assert endPoints.endPoint is not None

            for output in endPoints.outputs:
                await output.process(destPath.parent, continueOnError=continueOnError)
    else:
        destBackend = newFileSystemBackend(destPath)
        async with aclosing(sourceBackend), aclosing(destBackend):
            await copyFont(sourceBackend, destBackend)


def openFile(path, port):
    path = pathlib.Path(path).resolve()

    recentFiles = applicationSettings.value("recentFiles", [], type=list)
    recentFiles = [p for p in recentFiles if p != str(path)]
    applicationSettings.setValue("recentFiles", [str(path), *recentFiles][:10])

    assert path.is_absolute()
    assert path.drive or path.root == "/"
    params = {"project": path.as_posix()[1:] if not path.drive else path.as_posix()}

    if applicationSettings.value("openFontsInReadOnlyMode", False, type=bool):
        params["read-only"] = "true"

    sampleText = applicationSettings.value("editorSampleText", "")
    view = "editor" if sampleText else "fontoverview"

    urlParams = urlencode(params, safe="/", quote_via=quote)
    urlFragment = dumpURLFragment({"text": sampleText}) if sampleText else ""
    openURL(f"http://localhost:{port}/{view}.html?{urlParams}{urlFragment}")


def showMessageDialog(
    message,
    infoText,
    detailedText=None,
    icon=QMessageBox.Icon.Warning,
    buttons=None,
    defaultButton=None,
    parent=None,
):
    dialog = QMessageBox(parent)
    dialog.setWindowTitle("Fontra Pak")
    if icon is not None:
        dialog.setIcon(icon)
    dialog.setText(message)
    dialog.setInformativeText(infoText)
    if detailedText is not None:
        dialog.setDetailedText(detailedText)
    if buttons is not None:
        dialog.setStandardButtons(buttons)
    if defaultButton is not None:
        dialog.setDefaultButton(defaultButton)
        # FIXME: The following does *not* make "escape" equivalent to the default button
        dialog.setEscapeButton(defaultButton)

    return dialog.exec()


@dataclass
class FontraPakExportManager:
    appQueue: multiprocessing.Queue

    def getSupportedExportFormats(self):
        return [typ for (_name, typ) in exportFileTypes]

    async def exportAs(self, projectIdentifier, options):
        self.appQueue.put(("exportAs", (projectIdentifier, options)))


@dataclass
class ProjectOpenListener:
    appQueue: multiprocessing.Queue

    def projectOpened(self, projectIdentifier: str) -> None:
        self.appQueue.put(("projectOpened", (projectIdentifier,)))

    def projectClosed(self, projectIdentifier: str) -> None:
        self.appQueue.put(("projectClosed", (projectIdentifier,)))


def runFontraServer(host, port, pluginsDirectory, queue):
    configureDebugOutput(queue)

    projectManager = FileSystemProjectManager(
        None,
        exportManager=FontraPakExportManager(queue),
        projectOpenListener=ProjectOpenListener(queue),
    )

    server = FontraServer(
        host=host,
        httpPort=port,
        projectManager=projectManager,
        versionToken=secrets.token_hex(4),
        pluginsDirectory=(
            pathlib.Path(pluginsDirectory) if pluginsDirectory is not None else None
        ),
    )
    server.setup()
    server.run(showLaunchBanner=False)


class CallInMainThreadScheduler(QObject):
    signal = pyqtSignal(str)

    def __init__(self):
        super().__init__()
        self.signal.connect(self.receive)
        self.items = {}

    def receive(self, identifier):
        assert threading.current_thread() is threading.main_thread()
        function, args, kwargs = self.items.pop(identifier)
        function(*args, **kwargs)

    def schedule(self, function, args, kwargs):
        identifier = secrets.token_hex(4)
        self.items[identifier] = function, args, kwargs
        self.signal.emit(identifier)


_callInMainThreadScheduler = CallInMainThreadScheduler()


def callInMainThread(function, *args, **kwargs):
    _callInMainThreadScheduler.schedule(function, args, kwargs)


def callInNewThread(function, *args, **kwargs):
    thread = threading.Thread(target=function, args=args, kwargs=kwargs)
    thread.start()
    return thread


class QueueStream:
    def __init__(self, queue):
        self.queue = queue

    @property
    def encoding(self):
        return "utf-8"

    def write(self, text):
        if text:
            self.queue.put(("debugOutput", (text,)))
        return len(text)

    def flush(self):
        pass

    def isatty(self):
        return False


class QueueLogHandler(logging.Handler):
    def __init__(self, queue):
        super().__init__()
        self.queue = queue

    def emit(self, record):
        try:
            self.queue.put(("debugOutput", (self.format(record) + "\n",)))
        except Exception:
            self.handleError(record)


def configureDebugOutput(queue):
    if not isinstance(sys.stdout, QueueStream) or sys.stdout.queue is not queue:
        sys.stdout = QueueStream(queue)
    if not isinstance(sys.stderr, QueueStream) or sys.stderr.queue is not queue:
        sys.stderr = QueueStream(queue)

    rootLogger = logging.getLogger()
    rootLogger.setLevel(logging.INFO)
    if not any(
        isinstance(handler, QueueLogHandler) and handler.queue is queue
        for handler in rootLogger.handlers
    ):
        handler = QueueLogHandler(queue)
        handler.setFormatter(
            logging.Formatter(
                "%(asctime)s %(name)-17s %(levelname)-8s %(message)s",
                datefmt="%Y-%m-%d %H:%M:%S",
            )
        )
        rootLogger.addHandler(handler)


_qtMessageHandler = None


def configureQtMessageHandler(queue):
    global _qtMessageHandler

    originalStderr = sys.__stderr__

    def messageHandler(messageType, context, message):
        formattedMessage = qFormatLogMessage(messageType, context, message)
        if not formattedMessage.endswith("\n"):
            formattedMessage += "\n"
        queue.put(("debugOutput", (formattedMessage,)))
        if originalStderr is not None:
            try:
                originalStderr.write(formattedMessage)
                originalStderr.flush()
            except OSError:
                pass

    _qtMessageHandler = messageHandler
    qInstallMessageHandler(_qtMessageHandler)


def queueGetter(queue, callback):
    while True:
        item = queue.get()
        if item is None:
            break

        callInMainThread(callback, item)


def getSingleInstanceName():
    # A different copy of the app (another install, a frozen build, a source
    # checkout) gets its own name, so copies never hand files to each other.
    appPath = sys.executable if getattr(sys, "frozen", False) else __file__
    digest = hashlib.sha256(os.path.realpath(appPath).encode("utf-8")).hexdigest()
    return f"xyz.fontra.FontraPak.{digest[:12]}"


singleInstanceName = getSingleInstanceName()


def getPathsFromArguments(args):
    return [
        str(pathlib.Path(arg).resolve())
        for arg in args
        if not arg.startswith("-") and arg != "test-startup"
    ]


def connectToRunningInstance(paths):
    """Return True if another instance of this app is running. Send it the
    paths, if there are any."""
    socket = QLocalSocket()
    socket.connectToServer(singleInstanceName)
    if not socket.waitForConnected(500):
        return False
    # Allow the running instance to bring its window or the browser to the
    # foreground on Windows when opening files or raising an existing instance.
    if sys.platform == "win32":
        import ctypes

        ctypes.windll.user32.AllowSetForegroundWindow(-1)  # -1 = ASFW_ANY
    socket.write(json.dumps(paths).encode("utf-8"))
    socket.flush()
    socket.waitForBytesWritten(1000)
    socket.disconnectFromServer()
    if socket.state() != QLocalSocket.LocalSocketState.UnconnectedState:
        socket.waitForDisconnected(1000)
    return True


class SingleInstanceServer(QObject):
    """Receive font paths from later launches of the app."""

    def __init__(self, mainWindow):
        super().__init__()
        self.mainWindow = mainWindow
        self.server = QLocalServer(self)
        self.server.newConnection.connect(self.newConnection)
        self.server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        # We only get here if no running instance answered, so an existing
        # socket file is stale.
        QLocalServer.removeServer(singleInstanceName)
        if not self.server.listen(singleInstanceName):
            print("single instance server failed:", self.server.errorString())

    def newConnection(self):
        socket = self.server.nextPendingConnection()
        socket.disconnected.connect(socket.deleteLater)
        socket.readyRead.connect(lambda: self.readPaths(socket))
        if socket.bytesAvailable():
            self.readPaths(socket)

    def readPaths(self, socket):
        data = bytes(socket.readAll())
        if not data:
            return
        try:
            paths = json.loads(data.decode("utf-8"))
        except ValueError:
            return
        if not isinstance(paths, list):
            return
        socket.disconnectFromServer()
        if paths:
            self.mainWindow.openFiles([p for p in paths if isinstance(p, str)])
        else:
            self.mainWindow.showMainWindow()


def main():
    os.environ["SSL_CERT_FILE"] = certifi.where()

    # macOS already hands files to the running instance itself
    singleInstance = (
        sys.platform != "darwin"
        and "--new-instance" not in sys.argv
        and "test-startup" not in sys.argv
    )
    paths = getPathsFromArguments(sys.argv[1:])
    instanceRunning = singleInstance and connectToRunningInstance(paths)

    if instanceRunning:
        sys.exit(0)

    queue = multiprocessing.Queue()
    configureDebugOutput(queue)
    configureQtMessageHandler(queue)
    host = "localhost"
    port = findFreeTCPPort(host=host)
    serverProcess = multiprocessing.Process(
        target=runFontraServer,
        args=(
            host,
            port,
            applicationSettings.value("plugins-dir") or None,
            queue,
        ),
    )
    serverProcess.start()

    app = FontraApplication(sys.argv)
    app.setWindowIcon(QIcon(str(resourcePath("icon/FontraIcon.ico"))))

    def cleanup():
        queue.put(None)
        thread.join()
        process = psutil.Process(serverProcess.pid)
        for p in [process] + process.children(recursive=True):
            if sys.platform != "win32":
                p.send_signal(signal.SIGINT)
            else:
                p.terminate()

    app.aboutToQuit.connect(cleanup)

    mainWindow = FontraMainWidget(port)
    app.fileOpenedSignal.connect(lambda path: mainWindow.openFiles([path]))

    if singleInstance:
        singleInstanceServer = SingleInstanceServer(mainWindow)  # noqa: F841

    app.setStyleSheet(resourcePath("style/style.qss").read_text(encoding="utf-8"))

    thread = callInNewThread(queueGetter, queue, mainWindow.messageFromServer)

    mainWindow.show()

    # app.arguments()[0] is the program name; Qt has already removed its own options
    initialPaths = getPathsFromArguments(app.arguments()[1:])
    if initialPaths:
        QTimer.singleShot(0, lambda: mainWindow.openFiles(initialPaths))

    if "test-startup" in sys.argv:

        def delayedQuit():
            print("test-startup")
            app.quit()

        QTimer.singleShot(1500, delayedQuit)

    sys.exit(app.exec())


if __name__ == "__main__":
    multiprocessing.freeze_support()
    main()
