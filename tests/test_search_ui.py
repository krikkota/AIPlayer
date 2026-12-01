"""Exercise the real QML search field and navigation, without model or device dependencies."""
import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QUICK_CONTROLS_STYLE", "Basic")
os.environ.setdefault("QT_QUICK_BACKEND", "software")

from PySide6.QtCore import QObject, QPoint, QPointF, Qt, QUrl, QEventLoop, QTimer
from PySide6.QtGui import QFontDatabase, QWheelEvent
from PySide6.QtQml import QQmlApplicationEngine
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog
import shiboken6

from player.controller import Controller
from player.storage import Store

_application = None


def test_semantic_failure_does_not_replace_literal_search(tmp_path, monkeypatch):
    global _application
    _application = QApplication.instance() or QApplication([])
    monkeypatch.setattr(Controller, "checkModel", lambda self: None)
    store = Store(tmp_path)
    store.update(onboarded=True, semantic_model="fixture-model")
    controller = Controller(store)
    controller._segments = [dict(start=0, end=3, text="Срок и срок")]
    controller.update(transcriptReady=True)
    controller.findText("срок")
    def failure(*args):
        raise ValueError("Некорректный ответ локальной модели")
    monkeypatch.setattr("player.controller.semantic_search", failure)
    try:
        controller.findMeaning("обсуждение сроков")
        for _ in range(100):
            if not controller.state["busy"]:
                break
            QTest.qWait(10)
        assert controller.state["meaningError"] == "Некорректный ответ локальной модели"
        assert not controller.state["error"] and controller.state["searchCount"] == 2
        assert not controller.state["meaningPerformed"] and not controller.meaningResults
        controller.editMeaning("новая тема")
        assert not controller.state["meaningError"] and controller.state["searchCount"] == 2
    finally:
        controller.shutdown()


def test_empty_media_area_opens_dialog_and_accepts_file_drop(tmp_path, monkeypatch):
    from PySide6.QtCore import QMimeData
    from PySide6.QtGui import QDragEnterEvent, QDragMoveEvent, QDropEvent, QFileOpenEvent
    from PySide6.QtWidgets import QFileDialog
    from player.main import PlayerApplication
    import wave

    global _application
    _application = QApplication.instance() or PlayerApplication([])
    monkeypatch.setattr(Controller, "checkModel", lambda self: None)
    dialogs = []
    def choose_file(*args):
        dialogs.append(True)
        return "", ""
    monkeypatch.setattr(QFileDialog, "getOpenFileName", choose_file)
    store = Store(tmp_path / "data")
    store.update(onboarded=True)
    controller = Controller(store)
    _application.controller = controller
    assets = Path(__file__).resolve().parents[1] / "player/assets"
    engine = QQmlApplicationEngine()
    for name, value in [("bridge", controller), ("player", controller.player), ("sound", controller.audio)]:
        engine.rootContext().setContextProperty(name, value)
    engine.rootContext().setContextProperty("assetRoot", QUrl.fromLocalFile(str(assets) + "/").toString())
    engine.load(QUrl.fromLocalFile(str(assets.parent / "qml/Main.qml")))
    assert engine.rootObjects()
    window = engine.rootObjects()[0]
    try:
        QTest.qWait(100)
        QApplication.sendEvent(_application, QFileOpenEvent(QUrl()))
        assert not controller.state["error"]
        area = window.findChild(QQuickItem, "emptyMediaButton")
        for point in [QPointF(area.width()/2, area.height()/2), QPointF(20, 20), QPointF(area.width()-20, area.height()-20)]:
            QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, area.mapToScene(point).toPoint())
        assert len(dialogs) == 3
        window.requestActivate()
        area.forceActiveFocus()
        QTest.qWait(50)
        assert area.hasActiveFocus()
        assert not window.property("playbackKeysAllowed"), (window.property("activeFocusItem"), window.property("activeFocusControl"))
        QTest.keyClick(window, Qt.Key_Space)
        assert len(dialogs) == 4

        source = tmp_path / "перетаскивание.wav"
        with wave.open(str(source), "wb") as audio:
            audio.setnchannels(1)
            audio.setsampwidth(2)
            audio.setframerate(16000)
            audio.writeframes(b"\0\0" * 16000)
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(str(source))])
        point = area.mapToScene(QPointF(area.width()/2, area.height()/2)).toPoint()
        enter = QDragEnterEvent(QPointF(point), Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier)
        QApplication.sendEvent(window, enter)
        move = QDragMoveEvent(QPointF(point), Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier)
        QApplication.sendEvent(window, move)
        drop = QDropEvent(QPointF(point), Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier)
        QApplication.sendEvent(window, drop)
        QTest.qWait(50)
        assert drop.isAccepted()
        assert controller.state["hasMedia"] and controller.state["fileName"] == source.name
        QApplication.sendEvent(_application, QFileOpenEvent(str(source)))
        assert controller.state["fileName"] == source.name and not controller.state["error"]
        assert not area.property("visible")
        QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, point)
        assert len(dialogs) == 4  # loaded media does not reopen the file chooser
    finally:
        _application.controller = None
        controller.shutdown()
        for root in engine.rootObjects():
            shiboken6.delete(root)
        shiboken6.delete(engine)


def test_search_field_arrows_keyboard_empty_and_partial_transcript(tmp_path, monkeypatch):
    global _application
    _application = QApplication.instance() or QApplication([])
    assets = Path(__file__).resolve().parents[1] / "player/assets"
    for font in (assets / "fonts").glob("*.ttf"):
        QFontDatabase.addApplicationFont(str(font))
    monkeypatch.setattr(Controller, "checkModel", lambda self: None)
    store = Store(tmp_path)
    store.update(onboarded=True)
    controller = Controller(store)
    controller._segments = [
        {"start": 1, "end": 3, "text": "Срок и срок.", "words": [
            {"text": "Срок", "start": 1, "end": 1.5},
            {"text": "срок.", "start": 2, "end": 2.5}]},
        {"start": 4, "end": 6, "text": "Ещё один СРОК."}]
    controller._segments.extend({"start": 7+i*2, "end": 8+i*2, "text": "Нейтральная фраза для проверки прокрутки."} for i in range(16))
    controller._segments.append({"start": 50, "end": 52, "text": "Последний срок находится вне экрана."})
    controller.rebuild_rows()
    controller.update(transcriptReady=True)
    seeks = []
    controller.seekRequested.connect(seeks.append)
    engine = QQmlApplicationEngine()
    for name, value in [("bridge", controller), ("player", controller.player), ("sound", controller.audio)]:
        engine.rootContext().setContextProperty(name, value)
    engine.rootContext().setContextProperty("assetRoot", QUrl.fromLocalFile(str(assets) + "/").toString())
    engine.load(QUrl.fromLocalFile(str(assets.parent / "qml/Main.qml")))
    assert engine.rootObjects()
    window = engine.rootObjects()[0]
    try:
        QTest.qWait(100)
        transcript = window.findChild(QQuickItem, "transcriptView")
        pause = window.findChild(QObject, "transcriptFollowPause")
        motion = window.findChild(QObject, "transcriptFollowMotion")
        assert pause.property("interval") == 4000
        initial_scroll = transcript.property("contentY")
        for second in range(17, 36, 2):
            controller.updatePosition(second)
            if motion.property("running"):
                break
        assert motion.property("running")
        assert abs(transcript.property("contentY") - initial_scroll) < 1
        QTest.qWait(90)
        assert transcript.property("contentY") > initial_scroll

        point = transcript.mapToScene(QPointF(45, 45))
        wheel = QWheelEvent(point, point, QPoint(), QPoint(0, -120),
                            Qt.NoButton, Qt.NoModifier, Qt.ScrollPhase.NoScrollPhase, False)
        QApplication.sendEvent(window, wheel)
        QTest.qWait(100)
        assert not motion.property("running")
        assert pause.property("running") or transcript.property("manualFollowPending")
        ring = window.findChild(QQuickItem, "transcriptFollowRing")
        auto_follow = window.findChild(QQuickItem, "transcriptFollowSwitch")
        center = ring.mapToItem(auto_follow, QPointF(ring.width() / 2, ring.height() / 2))
        assert center == QPointF(auto_follow.width() / 2, auto_follow.height() / 2)
        assert ring.opacity() == 0
        QApplication.sendEvent(window, wheel)
        QTest.qWait(100)
        assert ring.opacity() == 0
        for _ in range(36):
            if ring.opacity() > 0.95:
                break
            QTest.qWait(25)
        assert ring.opacity() > 0.95 and 0.8 < ring.property("progress") < 1
        remaining = ring.property("progress")
        QTest.qWait(450)
        assert 0 < ring.property("progress") < remaining
        controller.updatePosition(1)
        assert not motion.property("running")
        pause.setProperty("interval", 180)
        for _ in range(25):
            if not pause.property("running") and not motion.property("running"):
                break
            QTest.qWait(40)
        assert not pause.property("running")
        assert ring.opacity() < 0.05
        assert motion.property("duration") >= 420
        assert abs(transcript.property("contentY") - initial_scroll) < 1

        controller.setTranscriptAutoScroll(False)
        controller.updatePosition(35)
        QTest.qWait(100)
        assert abs(transcript.property("contentY") - initial_scroll) < 1
        controller.updatePosition(1)
        controller.setTranscriptAutoScroll(True)
        for name in ["transportMain", "transportOptions"]:
            group = window.findChild(QQuickItem, name)
            buttons = [item for item in group.childItems() if item.property("iconName") is not None]
            centers = [item.y()+item.height()/2 for item in buttons]
            assert max(centers)-min(centers) < .5  # differently sized controls share a visual axis
        field = window.findChild(QQuickItem, "searchField")
        field.setProperty("text", "СрОк")
        QTest.qWait(50)
        assert controller.state["searchCount"] == 4 and seeks[-1] == 1000
        def find_item(name, parent=None):
            parent = parent or window.contentItem()
            if parent.objectName() == name:
                return parent
            for child in parent.childItems():
                found = find_item(name, child)
                if found is not None:
                    return found
            return None
        def click(name):
            item = find_item(name)
            point = item.mapToScene(QPointF(item.width()/2, item.height()/2)).toPoint()
            QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, point)
            QTest.qWait(50)
        controller._path = tmp_path / "запись.mp4"
        controller._complete = True
        export_path = tmp_path / "весь текст"
        save_formats = iter((0, 1, 0))

        def save_file(parent, title, suggestion, filters):
            return str(export_path), filters.split(";;")[next(save_formats)]

        monkeypatch.setattr(QFileDialog, "getSaveFileName", save_file)
        click("saveTranscript")
        plain_text = export_path.with_suffix(".txt").read_text(encoding="utf-8")
        assert "00:01  Срок и срок." in plain_text
        assert "Нейтральная фраза" in plain_text  # active search does not filter the export
        click("saveTranscript")
        subtitles = export_path.with_suffix(".srt").read_text(encoding="utf-8")
        assert "00:00:01,000 --> 00:00:03,000\nСрок и срок." in subtitles
        click("saveTranscript")
        assert "уже существует" in controller.state["error"]
        assert export_path.with_suffix(".txt").read_text(encoding="utf-8") == plain_text
        controller.dismissError()
        click("nextResult")
        assert controller.state["searchIndex"] == 1 and seeks[-1] == 2000
        click("previousResult")
        assert controller.state["searchIndex"] == 0
        field.forceActiveFocus()
        QTest.keyClick(window, Qt.Key_Return)
        assert controller.state["searchIndex"] == 1
        QTest.keyClick(window, Qt.Key_Return, Qt.ShiftModifier)
        assert controller.state["searchIndex"] == 0
        controller.setTranscriptAutoScroll(False)
        controller.navigateHit(-1)
        QTest.qWait(50)
        assert controller.state["searchIndex"] == 3 and seeks[-1] == 50000
        assert window.findChild(QObject, "transcriptView").property("contentY") > 0
        field.setProperty("text", "неттакойфразы")
        feedback = window.findChild(QObject, "searchFeedback")
        assert controller.state["searchCount"] == 0
        assert feedback.property("visible") and "Ничего не найдено" in feedback.property("text")
        assert not window.findChild(QObject, "nextResult").property("enabled")
        controller.update(busy=True, operation="transcribe", transcriptPartial=True)
        assert feedback.property("visible") and "Распознавание продолжается" in feedback.property("text")
        assert not find_item("saveTranscript").isVisible()
        controller.exportTranscript()  # would open the exhausted dialog fixture if not guarded
        controller._segments.append({"start": 53, "end": 55, "text": "Здесь неттакойфразы"})
        controller.rebuild_rows()
        assert controller.state["searchCount"] == 1  # new ASR output refreshes an existing query
        click("clearSearch")
        assert field.property("text") == "" and not controller.state["searchPerformed"]
        controller.update(busy=False, operation="", transcriptPartial=False)
        controller.store.update(semantic_model="fixture-model")
        controller.update(selectedModel="fixture-model")
        calls = []
        def empty_meaning(*args):
            calls.append(args[2])
            return {"hits": [], "kind": "completion"}
        monkeypatch.setattr("player.controller.semantic_search", empty_meaning)
        click("meaningTab")
        meaning_field = window.findChild(QQuickItem, "meaningQuery")
        meaning_field.setProperty("text", "другая тема")
        assert window.property("semantic") and not calls and not controller.state["busy"]
        click("semanticFind")
        loop = QEventLoop()
        timer = QTimer()
        timer.setInterval(20)
        timer.timeout.connect(lambda: loop.quit() if controller.state["meaningPerformed"] else None)
        timer.start()
        QTimer.singleShot(2000, loop.quit)
        loop.exec()
        timer.stop()
        assert calls == ["другая тема"] and controller.state["meaningCount"] == 0
        assert controller.state["meaningPerformed"] and "ничего не найдено" in window.findChild(QObject, "meaningFeedback").property("text")
        from types import SimpleNamespace
        from threading import Event
        installed = [
            dict(name="fixture-model", kind="completion", digest="one", fits=True, sizeLabel="1.9 ГБ"),
            dict(name="embedding-test", kind="embedding", digest="two", fits=True, sizeLabel="0.4 ГБ"),
            dict(name="too-large", kind="completion", digest="three", fits=False, sizeLabel="4.0 ГБ")]
        refreshes = []
        def refresh(self):
            refreshes.append(True)
            self.update(models=installed, ollamaState="ready")
        monkeypatch.setattr(Controller, "refreshOllama", refresh)
        controller.update(selectedModel="fixture-model")
        click("meaningSettingsButton")
        QTest.qWait(300)
        assert refreshes and not controller.state["settingsOpen"]
        combo = window.findChild(QQuickItem, "meaningModelCombo")
        assert combo.property("count") == 2  # models above the limit are excluded
        cancellation = Event()
        controller._operation = SimpleNamespace(cancel=cancellation)
        controller._meaning_hits = [dict(start=1, end=3, row=0, text="Срок")]
        controller.update(busy=True, operation="semantic", meaningPerformed=True, meaningCount=1, meaningIndex=0)
        click("meaningModelCombo")
        QTest.keyClick(window, Qt.Key_Down)
        controller.update(activeRow=5)  # playback updates must not rebuild the open dropdown
        assert combo.property("highlightedIndex") == 1
        QTest.keyClick(window, Qt.Key_Return)
        QTest.qWait(50)
        assert cancellation.is_set() and controller._operation is None
        assert not controller.state["busy"] and not controller.state["meaningPerformed"]
        assert controller.state["meaningCount"] == 0 and not controller._meaning_hits
        assert controller.state["selectedModel"] == "embedding-test"
        assert Store(store.root).settings["semantic_model"] == "embedding-test"
        assert combo.property("displayText") == "embedding-test"
        QTest.keyClick(window, Qt.Key_Escape)
        QTest.qWait(50)
        assert not controller.state["settingsOpen"]
        assert meaning_field.property("text") == "другая тема" and len(calls) == 1  # no automatic search
        click("transcriptTab")
        field.setProperty("text", "срок")
        literal_count = controller.state["searchCount"]
        controller.selectOllamaModel("fixture-model")
        assert literal_count > 0 and controller.state["searchCount"] == literal_count
        assert len(controller._hits) == literal_count  # model changes preserve literal results
        # The two sections have separate drafts/results. A literal search must
        # neither cancel a running model nor be overwritten by its late result.
        release = Event()
        def controlled_meaning(*args):
            calls.append(args[2])
            release.wait(2)
            return {"hits": [dict(start=1, end=3, row=0, text="Срок"),
                             dict(start=50, end=52, row=18, text="Последний срок")], "kind":"completion"}
        monkeypatch.setattr("player.controller.semantic_search", controlled_meaning)
        click("meaningTab")
        assert meaning_field.property("text") == "другая тема"
        meaning_field.setProperty("text", "Обсуждение сроков")
        click("semanticFind")
        running = controller._operation
        assert controller.state["busy"] and running is not None
        click("transcriptTab")
        field.setProperty("text", "Последний")
        assert controller.state["searchCount"] == 1 and not running.cancel.is_set()
        before_completion = list(seeks)
        release.set()
        for _ in range(50):
            if controller.state["meaningPerformed"]:
                break
            QTest.qWait(20)
        assert controller.state["meaningCount"] == 2 and controller.state["searchCount"] == 1
        assert seeks == before_completion  # background completion does not move playback
        click("meaningTab")
        assert meaning_field.property("text") == "Обсуждение сроков"
        click("meaningResult_0")
        assert seeks[-1] == 1000 and controller.state["meaningIndex"] == 0
        click("nextMeaning")
        assert seeks[-1] == 50000 and controller.state["meaningIndex"] == 1
        click("revealMeaning_1")
        assert not window.property("semantic") and field.property("text") == "Последний"
        click("meaningTab")
        assert controller.state["meaningCount"] == 2
        QTest.keyClick(window, Qt.Key_F, Qt.ControlModifier)
        assert not window.property("semantic") and field.hasActiveFocus()
        click("meaningTab")
        release.clear()
        click("semanticFind")
        running = controller._operation
        click("cancelMeaning")
        assert running.cancel.is_set() and not controller.state["busy"]
        release.set()
        QTest.qWait(100)
        assert not controller.state["meaningPerformed"] and not controller.meaningResults
        assert "остановлен" in controller.state["meaningNotice"]

        # A distant return fades briefly before showing the current phrase.
        click("transcriptTab")
        controller.setTranscriptAutoScroll(False)
        controller._segments.extend(
            {"start": 100 + i * 2, "end": 101 + i * 2, "text": "Дальняя строка расшифровки."}
            for i in range(100)
        )
        controller.rebuild_rows()
        controller.updatePosition(1)
        controller.selectRow(len(controller._segments) - 1, False, seek=False)
        field.setProperty("text", "")
        QTest.qWait(60)
        distant_scroll = transcript.property("contentY")
        assert distant_scroll > 2 * transcript.height()
        transition = window.findChild(QObject, "transcriptFollowTransition")
        click("transcriptFollowSwitch")
        assert transition.property("running") and transcript.property("contentY") == distant_scroll
        QTest.qWait(450)
        assert not transition.property("running")
        assert transcript.property("contentItem").opacity() == 1
        current_row = next(item for item in transcript.property("contentItem").childItems()
                           if item.property("index") == controller.state["activeRow"])
        top = current_row.mapToItem(transcript, QPointF()).y()
        assert -1 <= top and top + current_row.height() <= transcript.height() + 1

        # At a silent part of a paused recording, there may be no active row yet.
        controller.updatePosition(0)
        assert controller.state["activeRow"] == -1
        assert controller.transcriptFollowIndex() == 0
        pause.setProperty("interval", 4000)
        click("transcriptNewPhrases")
        QTest.qWait(370)
        assert transcript.property("atYEnd") and pause.property("running")
        assert controller.state["transcriptAutoScroll"]
        assert not transcript.property("tailPinned")
        # A wheel gesture at the very bottom still restarts the countdown.
        QApplication.sendEvent(window, wheel)
        for _ in range(45):
            if ring.opacity() > 0.95:
                break
            QTest.qWait(25)
        assert ring.opacity() > 0.95 and ring.property("progress") > 0.75
        for _ in range(110):
            if not pause.property("running") and transcript.property("atYBeginning"):
                break
            QTest.qWait(50)
        assert transcript.property("atYBeginning") and not pause.property("running")

        # The edge arrow pins new phrases only while GigaAM is running.
        controller.update(operation="transcribe", busy=True, transcriptPartial=True)
        click("transcriptNewPhrases")
        QTest.qWait(370)
        assert transcript.property("atYEnd") and transcript.property("tailPinned")
        assert not pause.property("running")
        for i in range(2):
            controller._segments.append({"text": "Только что распознанная фраза.",
                                         "start": 303 + i * 2, "end": 304 + i * 2})
            controller.rebuild_rows(animate=True)
            QTest.qWait(120)
            assert transcript.property("atYEnd")
        controller.update(operation="", busy=False, transcriptReady=True, transcriptPartial=False)
        controller.updatePosition(1)
        QTest.qWait(140)
        assert transcript.property("atYEnd") and transcript.property("tailPinned")
        controller.seekRequested.emit(1000)
        QTest.qWait(450)
        assert transcript.property("atYBeginning") and not transcript.property("tailPinned")

        click("transcriptFollowSwitch")
        controller.update(operation="transcribe", busy=True, transcriptPartial=True)
        click("transcriptNewPhrases")
        QTest.qWait(370)
        assert transcript.property("atYEnd") and not transcript.property("tailPinned")
        assert not pause.property("running")
        assert Store(tmp_path).settings["transcript_auto_scroll"] is False
    finally:
        controller.shutdown()
        for root in engine.rootObjects():
            shiboken6.delete(root)
        shiboken6.delete(engine)
