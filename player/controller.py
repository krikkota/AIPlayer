from __future__ import annotations

import os
import platform
import shutil
import subprocess
import urllib.error
from bisect import bisect_right
from logging import getLogger
from pathlib import Path
from time import monotonic

from PySide6.QtCore import QObject, Property, QThreadPool, QUrl, Signal, Slot, QTimer, Qt
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtWidgets import QFileDialog
from PySide6.QtMultimedia import QMediaPlayer, QAudioOutput

from . import asr, media, models, segmentation
from .jobs import Job, check_cancel
from .ollama import Ollama, semantic_search
from .storage import Store, atomic_json, media_key, read_json, read_transcript
from .security import local_media_path
from .search import text_hits, highlighted
from .transcript import TranscriptModel
from . import transcript_ink  # Registers the transcript renderer with QML.


class Controller(QObject):
    changed = Signal()
    rowsChanged = Signal()
    meaningResultsChanged = Signal()
    meaningSettingsRequested = Signal()
    ollamaModelsChanged = Signal()
    waveformChanged = Signal()
    mediaUrlChanged = Signal()
    seekRequested = Signal(int)
    clipRequested = Signal(float, float)
    rowRevealRequested = Signal(int)

    def __init__(self, store: Store):
        super().__init__()
        self.store = store
        self.player = QMediaPlayer(self)
        self.player.setObjectName("mediaPlayer")
        self.audio = QAudioOutput(self)
        self.audio.setVolume(0.7)
        self.player.setAudioOutput(self.audio)
        self.player.positionChanged.connect(lambda value: self.updatePosition(value / 1000))
        self.player.errorOccurred.connect(lambda code, text: self.mediaError(text))
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(2)
        self.neural_pool = QThreadPool(self)
        self.neural_pool.setMaxThreadCount(1)
        self._jobs = []
        self._operation = None
        self._discovery = None
        self._generation = 0
        self._path = None
        self._key = ""
        self._audio = ""
        self._url = ""
        self._segments = []
        self._base_segments = []
        self._sat_download = None
        self._sat_refinement = None
        self._rows = []
        self._transcript_model = TranscriptModel(self)
        self._peaks = []
        self._hits = []
        self._meaning_hits = []
        self._active = -1
        self._transcript_position = 0.0
        self._selection = (-1, -1)
        self._query = ""
        self._semantic_mode = False
        self._complete = False
        self._state = {"onboarding": not store.settings["onboarded"], "settingsOpen": False,
            "step": 0, "asrReady": False, "asrChecking": True, "asrPath": "", "asrVersion": "",
            "gigaamV4OfferDismissed": store.settings["gigaam_v4_offer_dismissed"],
            "setupBusy": False, "setupLabel": "Проверяем модель…", "setupFraction": -1.0,
            "setupCanResume": False, "setupBytes": 0, "setupTotal": sum(info[1] for info in models.FILES.values()), "setupSpeed": 0.0,
            "setupPhase": "checking", "ollamaInstalled": self.ollama_installed(),
            "satInstalled": models.sat_installed(store.root), "satEnabled": store.settings["sat_enabled"],
            "satDownloading": False, "satFraction": -1.0, "satDownloadMessage": "",
            "satRefining": False, "satNotice": "",
            "setupError": "", "ollamaState": "unknown", "ollamaError": "", "models": [],
            "selectedModel": store.settings["semantic_model"], "selectedKind": store.settings["semantic_kind"],
            "title": "Плеер", "fileName": "", "status": "Откройте видео или аудио",
            "busy": False, "operation": "", "fraction": -1.0, "error": "", "hasMedia": False,
            "transcriptAutoScroll": store.settings["transcript_auto_scroll"],
            "transcriptReady": False, "transcriptPartial": False, "searchCount": 0, "searchIndex": -1,
            "searchHint": "", "activeRow": -1, "selectedStart": -1, "selectedEnd": -1,
            "searchPerformed": False, "searchQuery": "", "searchError": "", "videoResolution": "",
            "meaningPerformed": False, "meaningQuery": "", "meaningCount": 0, "meaningIndex": -1,
            "meaningError": "", "meaningHint": "", "meaningNotice": "",
            "recent": store.settings["recent"], "lastExport": ""}
        QTimer.singleShot(0, self.checkModel)
        self.update(**models.download_status(store.root))

    @Property("QVariantMap", notify=changed)
    def state(self):
        return self._state

    @Slot(bool)
    def setTranscriptAutoScroll(self, enabled):
        if enabled != self._state["transcriptAutoScroll"]:
            self.store.update(transcript_auto_scroll=enabled)
            self.update(transcriptAutoScroll=enabled)

    @Property("QVariantList", notify=rowsChanged)
    def rows(self):
        return self._rows

    @Property(QObject, constant=True)
    def transcriptModel(self):
        return self._transcript_model

    @Property("QVariantList", notify=meaningResultsChanged)
    def meaningResults(self):
        return [{**hit, "time": self.formatTime(hit["start"]),
                 "endTime": self.formatTime(hit["end"]),
                 "text": " ".join(row["text"] for row in self._segments
                                   if row["start"] < hit["end"] and row["end"] > hit["start"])}
                for hit in self._meaning_hits]

    @Property("QVariantList", notify=ollamaModelsChanged)
    def meaningModels(self):
        return [model for model in self._state["models"] if model["fits"]]

    @Property("QVariantList", notify=waveformChanged)
    def waveform(self):
        return self._peaks

    @Property(str, notify=mediaUrlChanged)
    def mediaUrl(self):
        return self._url

    @Slot(QObject)
    def attachVideo(self, sink):
        self.player.setVideoSink(sink)
        def dimensions():
            size = sink.videoSize()
            self.update(videoResolution=f"{size.width()} × {size.height()}" if size.isValid() else "")
        sink.videoSizeChanged.connect(dimensions)
        dimensions()

    def update(self, **values):
        if self._state["operation"] == "transcribe" and values.get("operation", "transcribe") != "transcribe":
            self._transcript_model.finish_typing()
        models_changed = "models" in values and values["models"] != self._state["models"]
        self._state = {**self._state, **values}
        if models_changed:
            self.ollamaModelsChanged.emit()
        self.changed.emit()

    def job(self, function, result, progress=None, error=None, neural=False):
        job = Job(function)
        self._jobs.append(job)
        job.events.result.connect(result)
        if progress:
            job.events.progress.connect(progress)
        job.events.error.connect(error or (lambda text: self.update(error=text)))
        def done():
            if job in self._jobs:
                self._jobs.remove(job)
        job.events.finished.connect(done)
        (self.neural_pool if neural else self.pool).start(job)
        return job

    def operation(self, kind, function, result, label, neural=False):
        if self._operation:
            self._operation.cancel.set()
        generation = self._generation
        started = monotonic()
        self.update(busy=True, operation=kind, status=label, fraction=-1.0, error="")
        job = None
        def current():
            return generation == self._generation and self._operation is job
        def receive(value):
            if not current():
                return
            self._operation = None
            if kind == "transcribe" and value.get("complete"):
                self._transcript_model.finish_typing(quick=monotonic() - started < .8)
            self.update(busy=False, operation="", fraction=-1.0)
            if value.get("cancelled"):
                self.update(status="Операция отменена")
                if kind == "semantic":
                    self.update(meaningNotice="Поиск остановлен. Его можно запустить снова.")
            else:
                result(value)
        def progress(value):
            if not current():
                return
            self.update(status=value.get("label", label), fraction=value.get("fraction", -1.0))
            if "segments" in value:
                self._segments = value["segments"]
                self._complete = False
                self.update(transcriptReady=False, transcriptPartial=True)
                self.rebuild_rows(animate=kind == "transcribe")
                atomic_json(self.store.cache(self._key, "transcript.json"),
                            {"segments": self._segments, "complete": False})
        def failure(text):
            if current():
                self._operation = None
                self.update(busy=False, operation="", status="Не удалось завершить операцию")
                if kind == "semantic":
                    self.update(meaningError=text)
                else:
                    self.update(error=text)
        job = self.job(function, receive, progress, failure, neural)
        self._operation = job

    @Slot()
    def checkModel(self):
        if self._discovery or self._state["setupBusy"]:
            return
        self.update(asrChecking=True, setupPhase="checking", setupLabel="Проверяем модель…", setupError="")
        def result(value):
            self._discovery = None
            path, version = value["model"]
            if path:
                self.store.update(asr_path=path)
            self.update(asrChecking=False, asrReady=bool(path), asrPath=path, asrVersion=version,
                        setupPhase="ready" if path else "missing",
                        setupLabel="Модель готова" if path else "Нужна модель распознавания")
            if version == "v4":
                self.retireOldSpeechModel(path)
            if path and self._audio and not self._complete and not self._operation:
                self.transcribe()
        def failure(text):
            self._discovery = None
            self.update(asrChecking=False, setupPhase="error", setupError=text)
        self._discovery = self.job(
            lambda cancel, progress: {"model": models.discover(self.store.root, self.store.settings["asr_path"], cancel)},
            result, error=failure)

    @Slot()
    def chooseModelFolder(self):
        if self._state["setupBusy"] or self._state["asrChecking"]:
            return
        folder = QFileDialog.getExistingDirectory(None, "Папка модели GigaAM")
        if not folder:
            return
        self.update(setupBusy=True, setupPhase="verifying", setupLabel="Проверяем выбранную модель…", setupError="")
        def result(value):
            self.update(setupBusy=False)
            if value.get("cancelled"):
                self.update(setupPhase="paused", setupLabel="Проверка остановлена.")
                return
            self.store.update(asr_path=folder)
            self.update(asrReady=True, asrPath=folder, asrVersion=value["version"],
                        setupPhase="ready", setupLabel="Модель готова")
            if value["version"] == "v4":
                self.retireOldSpeechModel(folder)
            if self._audio and not self._complete and not self._operation:
                self.transcribe()
        def verify(cancel, progress):
            version, _ = models.verified_model(Path(folder), cancel)
            if not version:
                raise ValueError("В этой папке не удалось найти файлы GigaAM.")
            return {"version": version}
        self._setup_job = self.job(verify, result,
            error=lambda text: self.update(setupBusy=False, setupPhase="error", setupError=text))

    @Slot()
    def downloadModel(self):
        if self._state["setupBusy"] or self._state["asrChecking"] or self._state["asrVersion"] == "v4":
            return
        self.update(setupBusy=True, setupPhase="downloading", setupLabel="Подключаемся…", setupFraction=-1.0, setupError="", setupSpeed=0.0)
        def result(value):
            self.update(setupBusy=False, **models.download_status(self.store.root))
            if value.get("cancelled"):
                self.update(setupPhase="paused", setupLabel="Загрузка приостановлена. Можно продолжить с того же места.")
                return
            self.store.update(asr_path=value["path"])
            self.update(asrReady=True, asrPath=value["path"], asrVersion="v4",
                        setupPhase="ready", setupLabel="Модель готова", setupFraction=1.0)
            self.retireOldSpeechModel(value["path"])
            if self._audio and not self._complete and not self._operation:
                self.transcribe()
        def download(cancel, progress):
            try:
                return models.download(self.store.root, cancel, progress)
            except (urllib.error.URLError, TimeoutError) as error:
                check_cancel(cancel)
                raise ValueError("Не удалось связаться с сервером модели. Проверьте интернет и повторите: уже загруженная часть сохранена.") from error
        def progress(value):
            self.update(setupLabel=value.get("label", ""), setupFraction=value.get("fraction", -1.0),
                        setupPhase="verifying" if "целостность" in value.get("label", "") else "downloading",
                        setupBytes=value.get("bytes", self._state["setupBytes"]),
                        setupSpeed=value.get("speed", self._state["setupSpeed"]))
        self._setup_job = self.job(download, result, progress,
            lambda text: self.update(setupBusy=False, setupPhase="error", setupError=text,
                                     **models.download_status(self.store.root)))

    def retireOldSpeechModel(self, active_path):
        if not (self.store.root / "models" / models.LEGACY_ASR_DIRECTORY).is_dir():
            return
        self.job(lambda cancel, _: models.retire_v3(self.store.root, Path(active_path), cancel),
                 lambda _: None, error=lambda message: getLogger(__name__).warning(
                     "Could not remove retired GigaAM files: %s", message))

    @Slot()
    def upgradeSpeechModel(self):
        if self._state["asrChecking"] or self._state["setupBusy"] or self._state["asrVersion"] != "v3":
            return
        self.update(settingsOpen=True, step=0)
        self.downloadModel()

    @Slot()
    def dismissSpeechUpgrade(self):
        self.store.update(gigaam_v4_offer_dismissed=True)
        self.update(gigaamV4OfferDismissed=True)

    @Slot()
    def cancelSetup(self):
        if hasattr(self, "_setup_job"):
            self._setup_job.cancel.set()

    @Slot()
    def downloadSegmentation(self):
        if self._sat_download is not None:
            return
        self.update(satDownloading=True, satFraction=-1.0, satDownloadMessage="Подключаемся…", satNotice="")

        def download(cancel, progress):
            try:
                return models.download_sat(self.store.root, cancel, progress)
            except (urllib.error.URLError, TimeoutError) as error:
                check_cancel(cancel)
                raise ValueError("Проверьте интернет и повторите загрузку. Загруженная часть сохранена.") from error

        def progress(value):
            self.update(satFraction=value.get("fraction", -1.0), satDownloadMessage=value.get("label", ""))

        def result(value):
            self._sat_download = None
            installed = models.sat_installed(self.store.root)
            self.update(satDownloading=False, satInstalled=installed)
            if value.get("cancelled"):
                self.update(satDownloadMessage="Загрузка приостановлена. Её можно продолжить.")
                return
            self.update(satDownloadMessage="")
            self.setSegmentationEnabled(True)

        def failure(text):
            self._sat_download = None
            self.update(satDownloading=False, satDownloadMessage=text)

        self._sat_download = self.job(download, result, progress, failure)

    @Slot()
    def pauseSegmentationDownload(self):
        if self._sat_download is not None:
            self._sat_download.cancel.set()

    @Slot(bool)
    def setSegmentationEnabled(self, enabled):
        if enabled and not models.sat_installed(self.store.root):
            return
        self.store.update(sat_enabled=enabled)
        self.update(satEnabled=enabled, satNotice="")
        if enabled:
            self.refineTranscript()
        else:
            self.cancelTranscriptRefinement()
            if self._complete:
                self.applyTranscriptLayout(self._base_segments)

    def cancelTranscriptRefinement(self):
        if self._sat_refinement is not None:
            self._sat_refinement.cancel.set()
            self._sat_refinement = None
            self.update(satRefining=False)

    def refineTranscript(self):
        if (not self._complete or not self._base_segments or not self._state["satEnabled"]
                or not self._state["satInstalled"] or self._sat_refinement is not None):
            return
        original = self._base_segments
        generation = self._generation
        self.update(satRefining=True, satNotice="")

        def run(cancel, progress):
            return {"segments": segmentation.refine(original, self.store.root, cancel)}

        def current():
            return self._generation == generation and self._sat_refinement is job

        def result(value):
            if current():
                self._sat_refinement = None
                self.update(satRefining=False)
                if not value.get("cancelled"):
                    self.applyTranscriptLayout(value["segments"])

        def failure(text):
            if current():
                self._sat_refinement = None
                self.update(satRefining=False, satNotice="SaT не смогла обработать текст. Используется обычное разбиение.")

        job = self.job(run, result, error=failure, neural=True)
        self._sat_refinement = job

    def applyTranscriptLayout(self, segments):
        if self._segments == segments:
            return
        self.clearMeaning()
        self._segments = segments
        self._selection = (-1, -1)
        self._active = -1
        self._hits = []
        self.update(selectedStart=-1, selectedEnd=-1, activeRow=-1, searchIndex=-1)
        self.rebuild_rows(reset=True)
        self.updatePosition(self.player.position() / 1000)

    @Slot(int)
    def setStep(self, step):
        if self._state["setupBusy"]:
            return
        step = max(0, min(2 if self._state["onboarding"] else 1, step))
        self.update(step=step, setupError="")
        if step == 1:
            self.refreshOllama()

    @Slot()
    def finishSetup(self):
        if self._state["setupBusy"]:
            self.cancelSetup()
        self.store.update(onboarded=True)
        self.update(onboarding=False, settingsOpen=False)

    @Slot()
    def finishSetupAndOpen(self):
        self.finishSetup()
        self.openDialog()

    @staticmethod
    def ollama_installed():
        if platform.system() == "Darwin":
            return Path("/Applications/Ollama.app").is_dir() or (Path.home()/"Applications/Ollama.app").is_dir()
        if platform.system() == "Windows":
            return (Path(os.getenv("LOCALAPPDATA", ""))/"Programs/Ollama/ollama app.exe").is_file()
        return bool(shutil.which("ollama"))

    @Slot()
    def settings(self):
        self.update(settingsOpen=True, step=0, setupError="")
        self.checkModel()

    @Slot()
    def semanticSettings(self):
        self.meaningSettingsRequested.emit()

    @Slot()
    def closeSettings(self):
        if self._state["setupBusy"]:
            self.cancelSetup()
        self.update(settingsOpen=False)

    @Slot()
    def refreshOllama(self):
        if self._state["ollamaState"] == "checking":
            return
        self.update(ollamaState="checking", ollamaError="", ollamaInstalled=self.ollama_installed())
        def result(value):
            installed = value.get("models", [])
            self.update(models=installed, ollamaInstalled=True, ollamaState="ready" if installed else "empty")
        self.job(lambda cancel, progress: {"models": Ollama().models(cancel)}, result,
            error=lambda text: self.update(ollamaState="offline", ollamaError=text))

    @Slot(str)
    def selectOllamaModel(self, name):
        model = next((m for m in self._state["models"] if m["name"] == name), None)
        if not model or not model["fits"]:
            self.update(ollamaError="Выберите совместимую модель размером до 3 ГБ.")
            return
        changed = (name, model["kind"], model["digest"]) != (
            self.store.settings["semantic_model"], self.store.settings["semantic_kind"],
            self.store.settings["semantic_digest"])
        if changed:
            self.clearMeaning()
        self.store.update(semantic_model=name, semantic_kind=model["kind"], semantic_digest=model["digest"])
        self.update(selectedModel=name, selectedKind=model["kind"], ollamaError="")

    @Slot()
    def launchOllama(self):
        try:
            if platform.system() == "Darwin":
                subprocess.Popen(["/usr/bin/open", "-a", "Ollama"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            elif platform.system() == "Windows":
                path = Path(os.getenv("LOCALAPPDATA", "")) / "Programs/Ollama/ollama app.exe"
                if not path.exists():
                    raise FileNotFoundError()
                os.startfile(path)
            else:
                binary = shutil.which("ollama")
                if not binary:
                    raise FileNotFoundError()
                subprocess.Popen([binary, "serve"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            QTimer.singleShot(1800, self.refreshOllama)
        except OSError:
            self.installOllama()

    @Slot()
    def installOllama(self):
        suffix = {"Windows":"/windows", "Darwin":"/mac", "Linux":"/linux"}.get(platform.system(), "")
        QDesktopServices.openUrl(QUrl("https://ollama.com/download"+suffix))

    @Slot()
    def openDialog(self):
        name, _ = QFileDialog.getOpenFileName(None, "Открыть видео или аудио", "",
            "Медиа (*.mp4 *.mkv *.mov *.webm *.avi *.m4v *.mp3 *.wav *.m4a *.flac *.ogg *.opus *.aac);;Все файлы (*)")
        if name:
            self.openMedia(name)

    @Slot(str)
    def openMedia(self, name):
        try:
            path = local_media_path(name)
        except (OSError, ValueError) as error:
            self.update(error=str(error) if isinstance(error, ValueError) else "Файл недоступен. Возможно, он был перемещён.")
            return
        if self._operation:
            self._operation.cancel.set()
            self._operation = None
        self.cancelTranscriptRefinement()
        self._generation += 1
        self._path = path.resolve()
        self._key = media_key(self._path)
        self._audio = ""
        self._peaks = []
        self.waveformChanged.emit()
        cached = read_transcript(self.store.cache(self._key, "transcript.json"))
        self._base_segments = asr.regroup_cached_segments(cached.get("segments", []))
        self._segments = self._base_segments
        self._complete = cached.get("complete", False)
        self._query = ""
        self._semantic_mode = False
        self._hits = []
        self.clearMeaning()
        self._active = -1
        self._transcript_position = 0.0
        self._selection = (-1, -1)
        self.rebuild_rows(reset=True)
        self._url = QUrl.fromLocalFile(str(self._path)).toString()
        self.mediaUrlChanged.emit()
        self.player.setSource(QUrl.fromLocalFile(str(self._path)))
        self.player.play()
        self.store.recent(self._path)
        self.update(title=self._path.stem, fileName=self._path.name, hasMedia=True, error="",
                    recent=self.store.settings["recent"], transcriptReady=self._complete,
                    transcriptPartial=bool(self._segments) and not self._complete, activeRow=-1,
                    selectedStart=-1, selectedEnd=-1, searchCount=0, searchIndex=-1, searchHint="",
                    searchPerformed=False, searchQuery="", searchError="")
        self.update(satNotice="")
        self.refineTranscript()
        source, target = self._path, self.store.cache(self._key, "audio.wav")
        def ready(value):
            self._audio = value["audio"]
            self._peaks = value["waveform"]
            self.waveformChanged.emit()
            self.update(status="Расшифровка сохранена" if self._complete else "Звуковая дорожка готова")
            if not self._complete and self._state["asrReady"]:
                self.transcribe()
            elif not self._complete and not self._state["asrChecking"]:
                self.update(status="Настройте GigaAM для расшифровки")
        self.operation("prepare", lambda cancel, progress: media.prepare_audio(source, target, cancel, progress),
                       ready, "Подготавливаем звуковую дорожку…")

    @Slot()
    def transcribe(self):
        if not self._audio or not self._state["asrReady"]:
            self.settings()
            return
        audio, folder = Path(self._audio), Path(self._state["asrPath"])
        self.cancelTranscriptRefinement()
        self.clearMeaning()
        def result(value):
            self._segments = value["segments"]
            self._base_segments = self._segments
            self._complete = True
            atomic_json(self.store.cache(self._key, "transcript.json"), value)
            self.rebuild_rows()
            self.update(transcriptReady=True, transcriptPartial=False,
                        status="Расшифровка сохранена" if self._segments else "Речь не обнаружена")
            self.refineTranscript()
        self.operation("transcribe", lambda cancel, progress: asr.transcribe(audio, folder, cancel, progress),
                       result, "Загружаем GigaAM…", neural=True)

    def rebuild_rows(self, reset=False, animate=False):
        if self._query:
            index = self._state["searchIndex"]
            previous = self._hits[index] if 0 <= index < len(self._hits) else None
            self._hits = text_hits(self._segments, self._query)
            index = next((i for i, hit in enumerate(self._hits)
                          if previous and (hit["row"], hit["offset"]) ==
                          (previous["row"], previous.get("offset"))), 0 if self._hits else -1)
            self.update(searchCount=len(self._hits), searchIndex=index,
                        searchPerformed=True, searchQuery=self._query)
        active = self._hits[self._state["searchIndex"]] if 0 <= self._state["searchIndex"] < len(self._hits) else None
        literal = bool(self._query)
        matches = {}
        for hit in self._hits:
            matches.setdefault(hit["row"], []).append(hit)
        self._rows = [{**row, "time": self.formatTime(row["start"]), "row": i,
                       "match": i in matches,
                       "richText": highlighted(row["text"],
                            matches.get(i, []) if literal else [], active)}
                      for i, row in enumerate(self._segments)]
        self._transcript_model.replace(self._rows, reset, animate)
        self.rowsChanged.emit()

    @Slot(str, result=str)
    def baseName(self, path):
        return Path(path).name

    @Slot(float, result=str)
    def formatTime(self, seconds):
        seconds = max(0, int(seconds))
        hours, remainder = divmod(seconds, 3600)
        minutes, seconds = divmod(remainder, 60)
        return f"{hours}:{minutes:02}:{seconds:02}" if hours else f"{minutes:02}:{seconds:02}"

    @Slot(result=int)
    def transcriptFollowIndex(self):
        if not self._segments:
            return -1
        index = bisect_right(self._segments, self._transcript_position, key=lambda row: row["start"])
        return max(0, index - 1)

    @Slot(float)
    def updatePosition(self, seconds):
        self._transcript_position = seconds
        active = next((i for i, row in enumerate(self._segments) if row["start"] <= seconds <= row["end"]), -1)
        if active != self._active:
            self._active = active
            self.update(activeRow=active)

    @Slot(int, bool)
    def selectRow(self, index, extend, seek=True):
        if not 0 <= index < len(self._segments):
            return
        anchor = self._selection[0] if extend and self._selection[0] >= 0 else index
        self._selection = (anchor, index)
        low, high = sorted(self._selection)
        self.update(selectedStart=low, selectedEnd=high)
        if not extend and seek:
            self.seekRequested.emit(round(self._segments[index]["start"] * 1000))
        self.rowRevealRequested.emit(index)
        if extend:
            self.trimSelection()

    @Slot(int)
    def selectRowFromPointer(self, index):
        self.selectRow(index, bool(QGuiApplication.keyboardModifiers() & Qt.ShiftModifier))

    @Slot()
    def trimSelection(self):
        low, high = sorted(self._selection)
        if low >= 0:
            index = self._state["meaningIndex"]
            if self._semantic_mode and low == high and 0 <= index < len(self._meaning_hits):
                hit = self._meaning_hits[index]
                if hit["row"] == low:
                    self.clipRequested.emit(hit["start"], hit["end"])
                    return
            self.clipRequested.emit(self._segments[low]["start"], self._segments[high]["end"])

    @Slot(str)
    def findText(self, query):
        self._query = query.strip()
        self._hits = []
        self.update(searchCount=0, searchIndex=-1, searchHint="", searchError="",
                    searchPerformed=bool(self._query), searchQuery=self._query)
        self.rebuild_rows()
        if self._hits:
            self.navigateHit(0)

    @Slot(str)
    def findMeaning(self, query):
        query = query.strip()
        if len(query)>2000:
            self.update(meaningError="Сократите запрос до 2000 символов: опишите одну тему или вопрос.")
            return
        if not query or not self._segments:
            return
        if self._state["busy"]:
            self.update(meaningError="Дождитесь завершения текущей обработки или отмените её.")
            return
        if self._state["satRefining"]:
            self.update(meaningError="Плеер ещё уточняет границы фраз. Попробуйте через несколько секунд.")
            return
        if not self._state["transcriptReady"]:
            self.update(meaningError="Сначала дождитесь готовой расшифровки.")
            return
        model = self.store.settings["semantic_model"]
        if not model:
            self.semanticSettings()
            return
        self._meaning_hits = []
        self.meaningResultsChanged.emit()
        self.update(meaningPerformed=False, meaningQuery=query, meaningCount=0, meaningIndex=-1,
                    meaningError="", meaningHint="", meaningNotice="")
        segments = list(self._segments)
        cache = self.store.cache(self._key, "embeddings.npz")
        def result(value):
            self._meaning_hits = value["hits"]
            self.meaningResultsChanged.emit()
            self.update(meaningCount=len(self._meaning_hits), meaningIndex=-1,
                        meaningPerformed=True, meaningQuery=query,
                        status=f"Найдено фрагментов: {len(self._meaning_hits)}",
                        meaningHint="По близости к теме" if value.get("kind") == "embedding" else "По выбранной теме")
        self.operation("semantic", lambda cancel, progress: semantic_search(
            Ollama(), model, query, segments, cache, cancel, progress), result, "Подключаем выбранную модель…", True)

    @Slot()
    def clearSearch(self):
        self._query = ""
        self._hits = []
        self.update(searchPerformed=False, searchQuery="", searchCount=0, searchIndex=-1, searchHint="", searchError="")
        self.rebuild_rows()

    @Slot(bool)
    def setSearchSection(self, semantic):
        self._semantic_mode = semantic

    @Slot(str)
    def editMeaning(self, query):
        if query.strip() != self._state["meaningQuery"]:
            self.clearMeaning()
            self.update(meaningQuery=query.strip())

    @Slot()
    def clearMeaning(self):
        self._cancel_meaning()
        self._meaning_hits = []
        self.meaningResultsChanged.emit()
        self.update(meaningPerformed=False, meaningQuery="", meaningCount=0, meaningIndex=-1,
                    meaningError="", meaningHint="", meaningNotice="")

    @Slot()
    def cancelMeaning(self):
        self._cancel_meaning()
        self.update(meaningNotice="Поиск остановлен. Его можно запустить снова.")

    def _cancel_meaning(self):
        if self._state["operation"] == "semantic" and self._operation:
            self._operation.cancel.set()
            self._operation = None
            self.update(busy=False, operation="", fraction=-1.0, status="Поиск отменён")

    @Slot(int)
    def selectMeaningResult(self, index):
        if not 0 <= index < len(self._meaning_hits):
            return
        hit = self._meaning_hits[index]
        self.update(meaningIndex=index)
        self.selectRow(hit["row"], False, False)
        self.seekRequested.emit(round(hit["start"] * 1000))

    @Slot(int)
    def navigateMeaning(self, direction):
        if self._meaning_hits:
            current = self._state["meaningIndex"]
            index = (current + direction if current >= 0 else -1 if direction < 0 else 0) % len(self._meaning_hits)
            self.selectMeaningResult(index)

    @Slot(int)
    def navigateHit(self, direction):
        if not self._hits:
            return
        current = self._state["searchIndex"]
        index = ((current + direction) if current >= 0 else (len(self._hits)-1 if direction < 0 else 0)) % len(self._hits)
        hit = self._hits[index]
        self.update(searchIndex=index)
        self.rebuild_rows()
        self.selectRow(hit["row"], False, False)
        self.seekRequested.emit(round(hit["start"] * 1000))

    @Slot(int)
    def navigateTranscript(self, direction):
        if self._query:
            self.navigateHit(direction)
        elif self._segments:
            current = self._selection[1] if self._selection[1] >= 0 else self._active
            index = (current + direction) % len(self._segments) if current >= 0 else (len(self._segments)-1 if direction < 0 else 0)
            self.selectRow(index, False)

    @Slot(float, float, bool)
    def exportClip(self, start, end, video):
        if self._path is None or self._state["busy"]:
            return
        suffix = ".mp4" if video else ".wav"
        suggested = self._path.with_name(f"{self._path.stem} — фрагмент{suffix}")
        filters = "Видео MP4 (*.mp4)" if video else "Аудио WAV (*.wav);;Аудио FLAC (*.flac);;Аудио M4A (*.m4a)"
        name, _ = QFileDialog.getSaveFileName(None, "Сохранить фрагмент", str(suggested), filters)
        if not name:
            return
        output = Path(name)
        if not output.suffix:
            output = output.with_suffix(suffix)
        source = self._path
        def result(value):
            self.update(status="Фрагмент сохранён", lastExport=value["path"])
        self.operation("export", lambda cancel, progress: media.export_clip(source, output, start, end,
                       video, cancel, progress), result, "Сохраняем фрагмент…")

    @Slot()
    def exportTranscript(self):
        if (self._path is None or not self._complete or not self._segments
                or self._state["operation"] == "transcribe" or self._state["satRefining"]):
            return
        source = self._path
        segments = self._segments
        text_filter = "Текст с таймкодами (*.txt)"
        subtitle_filter = "Субтитры SRT (*.srt)"
        name, selected = QFileDialog.getSaveFileName(None, "Сохранить расшифровку",
            str(source.with_name(f"{source.stem} — расшифровка")), f"{text_filter};;{subtitle_filter}")
        if not name:
            return
        target = Path(name)
        if target.suffix.lower() not in {".txt", ".srt"}:
            suffix = ".srt" if selected == subtitle_filter else ".txt"
            target = target.with_name(target.name + suffix)
        if target.suffix.lower() == ".txt":
            text = "\n\n".join(f"{self.formatTime(s['start'])}  {s['text']}" for s in segments) + "\n"
        else:
            def timestamp(seconds):
                millis = max(0, round(seconds * 1000))
                hours, rest = divmod(millis, 3600000)
                minutes, rest = divmod(rest, 60000)
                secs, ms = divmod(rest, 1000)
                return f"{hours:02}:{minutes:02}:{secs:02},{ms:03}"
            text = "\n\n".join(f"{i+1}\n{timestamp(s['start'])} --> {timestamp(s['end'])}\n{s['text']}"
                               for i, s in enumerate(segments)) + "\n"
        try:
            with target.open("x", encoding="utf-8") as stream:
                stream.write(text)
            self.update(status="Расшифровка экспортирована", lastExport=str(target))
        except FileExistsError:
            self.update(error="Файл уже существует. Выберите новое имя для расшифровки.")
        except OSError as error:
            self.update(error=str(error))

    @Slot()
    def copyTranscript(self):
        QGuiApplication.clipboard().setText("\n\n".join(s["text"] for s in self._segments))
        self.update(status="Текст скопирован")

    @Slot()
    def revealExport(self):
        path = self._state.get("lastExport")
        if path:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(path).parent)))

    @Slot()
    def cancelOperation(self):
        if self._state["operation"] == "semantic":
            self.cancelMeaning()
            return
        if self._operation:
            self._operation.cancel.set()

    @Slot(str)
    def mediaError(self, text):
        self.update(error="Не удалось воспроизвести файл: " + text)

    @Slot()
    def dismissError(self):
        self.update(error="")

    def shutdown(self):
        self.player.stop()
        for job in self._jobs:
            job.cancel.set()
        self.pool.waitForDone(2500)
        self.neural_pool.waitForDone(5000)

