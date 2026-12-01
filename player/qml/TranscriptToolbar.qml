import QtQuick
import QtQuick.Layouts

Item {
    id: control
    objectName: "transcriptToolbar"
    required property bool navigationEnabled
    required property bool searching
    required property bool showScroll
    required property bool automatic
    required property bool atBottom
    required property bool canJump
    required property bool willPin
    required property bool countdownVisible
    required property real remaining
    required property bool showSave
    required property bool canSave
    signal navigate(int direction)
    signal automaticToggled(bool value)
    signal edgeRequested()
    signal saveRequested()
    implicitWidth: buttons.implicitWidth + 6
    implicitHeight: 40

    component Divider: Rectangle {
        Layout.preferredWidth: 1
        Layout.preferredHeight: 18
        Layout.leftMargin: 4
        Layout.rightMargin: 4
        color: "#39383f"
    }

    Rectangle {
        anchors.fill: parent
        radius: height / 2
        color: "#df202025"
        border.color: "#a34d4d56"
    }

    RowLayout {
        id: buttons
        anchors.fill: parent
        anchors.leftMargin: 3
        anchors.rightMargin: 3
        spacing: 0

        PButton {
            objectName: "previousResult"
            Layout.preferredWidth: 34
            Layout.preferredHeight: 34
            circular: true
            quiet: true
            iconName: "chevron-left"
            hint: control.searching ? "Предыдущий результат · Shift+Enter" : "Предыдущая фраза"
            enabled: control.navigationEnabled
            onClicked: control.navigate(-1)
        }

        PButton {
            objectName: "nextResult"
            Layout.preferredWidth: 34
            Layout.preferredHeight: 34
            circular: true
            quiet: true
            iconName: "chevron-right"
            hint: control.searching ? "Следующий результат · Enter" : "Следующая фраза"
            enabled: control.navigationEnabled
            onClicked: control.navigate(1)
        }

        Divider { visible: control.showScroll }

        PButton {
            objectName: "transcriptFollowSwitch"
            visible: control.showScroll
            Layout.preferredWidth: 36
            Layout.preferredHeight: 34
            circular: true
            quiet: true
            checkable: true
            checked: control.automatic
            hint: "Следовать за записью"
            Accessible.name: hint
            Accessible.description: control.countdownVisible ? "Скоро вернёмся к текущей фразе" : ""
            contentItem: Item {
                Image {
                    anchors.centerIn: parent
                    width: 16
                    height: 16
                    source: assetRoot + "icons/play.svg"
                    sourceSize: Qt.size(32, 32)
                    opacity: control.automatic ? 1 : .48
                    Behavior on opacity { NumberAnimation { duration: 170 } }
                }
                Rectangle {
                    anchors.centerIn: parent
                    width: 19
                    height: 1.5
                    radius: .75
                    color: "#b6b3bf"
                    rotation: -45
                    opacity: control.automatic ? 0 : 1
                    Behavior on opacity { NumberAnimation { duration: 170 } }
                }
            }

            Canvas {
                id: ring
                objectName: "transcriptFollowRing"
                anchors.centerIn: parent
                width: 34
                height: 34
                readonly property real progress: control.remaining
                opacity: control.countdownVisible ? 1 : 0
                visible: opacity > 0
                Behavior on opacity { NumberAnimation { duration: 130; easing.type: Easing.OutCubic } }
                onVisibleChanged: if (visible) requestPaint()
                onProgressChanged: if (visible) requestPaint()
                onPaint: {
                    const ctx = getContext("2d")
                    const c = width / 2
                    ctx.clearRect(0, 0, width, height)
                    ctx.lineWidth = 2
                    ctx.lineCap = "round"
                    ctx.strokeStyle = "#423b52"
                    ctx.beginPath()
                    ctx.arc(c, c, c - 2, 0, 2 * Math.PI)
                    ctx.stroke()
                    if (progress > 0) {
                        ctx.strokeStyle = "#c8b8ff"
                        ctx.beginPath()
                        ctx.arc(c, c, c - 2, -Math.PI / 2, -Math.PI / 2 + 2 * Math.PI * progress)
                        ctx.stroke()
                    }
                }
            }

            onClicked: control.automaticToggled(checked)
        }

        Item {
            visible: control.showScroll
            Layout.preferredWidth: 38
            Layout.preferredHeight: 38
            PButton {
                id: edge
                objectName: "transcriptNewPhrases"
                anchors.fill: parent
                circular: true
                quiet: true
                enabled: control.canJump
                Accessible.name: control.atBottom ? "К началу расшифровки"
                    : control.willPin ? "Следовать за новыми фразами" : "К концу расшифровки"
                contentItem: Item {
                    Image {
                        objectName: "transcriptEdgeArrow"
                        anchors.centerIn: parent
                        width: 17
                        height: 17
                        source: assetRoot + "icons/chevron-down.svg"
                        sourceSize: Qt.size(34, 34)
                        rotation: control.atBottom ? 180 : 0
                        Behavior on rotation {
                            NumberAnimation { duration: 180; easing.type: Easing.InOutCubic }
                        }
                    }
                }
                onClicked: control.edgeRequested()
            }
        }

        Divider { visible: control.showSave }

        PButton {
            objectName: "saveTranscript"
            visible: control.showSave
            enabled: control.canSave
            Layout.preferredWidth: 34
            Layout.preferredHeight: 34
            circular: true
            quiet: true
            iconName: "download"
            hint: "Сохранить расшифровку"
            onClicked: control.saveRequested()
        }
    }
}
