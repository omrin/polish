"""The one-time consent shown the first time live checking is turned on."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QMessageBox

TITLE = "Polish - live checking"
VIA_ACCOUNT = "the Polish service, which passes them to Claude (Anthropic) and doesn't store them"
VIA_KEY = "Claude (Anthropic) with your API key"


def consent_text(uses_account: bool) -> str:
    dest = VIA_ACCOUNT if uses_account else VIA_KEY
    return (
        "Turn on live checking?\n\n"
        "While it's on, Polish reads the text box you are typing in, in apps like Outlook, Word and Notepad, "
        f"and sends changed paragraphs to {dest} about a second after you pause.\n\n"
        "Never sent: password fields, apps on the exclude list (browsers use the Chrome extension, password "
        "managers, terminals), text over 6,000 characters, anything while you're idle.\n\n"
        "Don't use it for patient-identifiable or other confidential text unless your organization allows it."
    )


def make_consent_box(uses_account: bool, parent=None) -> QMessageBox:
    box = QMessageBox(parent)
    box.setWindowTitle(TITLE)
    box.setIcon(QMessageBox.Question)
    box.setText(consent_text(uses_account))
    box.setTextFormat(Qt.PlainText)
    box.turn_on = box.addButton("Turn on", QMessageBox.AcceptRole)
    box.not_now = box.addButton("Not now", QMessageBox.RejectRole)
    box.setDefaultButton(box.not_now)
    box.setWindowFlag(Qt.WindowStaysOnTopHint)
    return box


def ask_live_consent(uses_account: bool, parent=None) -> bool:
    box = make_consent_box(uses_account, parent)
    box.exec()
    return box.clickedButton() is box.turn_on
