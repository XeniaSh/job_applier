"""Explicit outcome menus; no vacancy resend or conversational state machine."""
import re

from app.resume_policy import RESUME_VARIANT_IDS
from app.storage.application_outcomes import KINDS
from app.telegram.models import TelegramInlineButton
from app.telegram.client import TelegramMessageNotModifiedError

CHOICES = {
    "human": ("human_response", "reported", {}),
    "positive": ("positive_response", "reported", {}),
    "hrs": ("hr_screen", "scheduled", {}), "hrc": ("hr_screen", "completed", {}),
    "techs": ("technical_interview", "scheduled", {}), "techc": ("technical_interview", "completed", {}),
    "others": ("other_interview", "scheduled", {}), "otherc": ("other_interview", "completed", {}),
    "reject": ("rejection", "reported", {}), "rejecth": ("rejection", "reported", {"human": True}),
    "offer": ("offer", "reported", {}), "withdraw": ("withdrawn", "reported", {}),
}


def menu(attempt, view="main"):
    def button(label, choice):
        data = f"ao:{attempt['attempt_id']}:{attempt['revision']}:{choice}"
        if len(data.encode()) > 64:
            raise ValueError("Outcome callback too long")
        return TelegramInlineButton(text=label, callback_data=data)

    if view == "resume":
        rows = [[button(profile, "r" + str(i))] for i, profile in enumerate(RESUME_VARIANT_IDS)]
        rows += [[button("Unknown / clear", "rx")], [button("Back", "main")]]
    elif view == "method":
        rows = [[button("Manual", "mm"), button("Prepare-assisted", "mp")],
                [button("Unknown / clear", "mx"), button("Back", "main")]]
    elif view == "viable":
        rows = [[button("Viable employment route", "vy")], [button("Not viable", "vn")],
                [button("Unknown / clear", "vx"), button("Back", "main")]]
    else:
        rows = [[button("Human reply", "human"), button("Positive / next stage", "positive")],
                [button("HR scheduled", "hrs"), button("HR completed", "hrc")],
                [button("Tech scheduled", "techs"), button("Tech completed", "techc")],
                [button("Other scheduled", "others"), button("Other completed", "otherc")],
                [button("Rejection (unspecified)", "reject"), button("Human rejection", "rejecth")],
                [button("Offer", "offer"), button("Withdrawn", "withdraw")],
                [button("Resume used (optional)", "resume"), button("Method (optional)", "method")]]
        if any(e["kind"] == "offer" for e in attempt["effective_events"]):
            rows.append([button("Offer route (optional)", "viable")])
        outcomes = [e for e in attempt["effective_events"] if e["kind"] in KINDS]
        if outcomes:
            rows.append([button("Undo last outcome / confirmation", "u" + str(outcomes[-1]["event_id"]))])
    text = (f"Application {attempt['attempt_id']} — {attempt.get('company') or 'unknown employer'}\n"
            f"Latest recorded outcome: {attempt['stage']}\nSubmitted resume: {attempt['resume_profile'] or 'unknown'}; "
            f"method: {attempt['method'] or 'unknown'}\n"
            "Choose an update. Automatic acknowledgements are not human replies.\n"
            "Recording time is saved now; occurrence/appointment dates and notes are optional via application-outcome CLI.")
    if view == "method":
        text += "\nPrepare-assisted includes partial autofill followed by manual completion."
    if attempt["note"]:
        text += "\nNote: " + attempt["note"]
    return text, rows


def handle_outcome_callback(*, data, callback_id, chat_id, message_id, storage, client):
    match = re.fullmatch(r"ao:([a-f0-9]{16}):([0-9]{1,20}):([a-z0-9]+)", data)
    if not match:
        raise ValueError("Invalid outcome callback")
    attempt_id, revision, choice = match.groups()
    store = storage.outcome_store()
    attempt = store.read(attempt_id)
    if attempt["voided_at"] or storage.get_message_ref(source=attempt["source"], external_id=attempt["external_id"], chat_id=chat_id) is None:
        raise ValueError("Application is not available in this chat")
    view, details, correction = "main", {}, None
    if choice in {"main", "resume", "method", "viable"}:
        view = choice
    else:
        kind, phase = "details", "reported"
        if choice in CHOICES:
            kind, phase, details = CHOICES[choice]
        elif re.fullmatch(r"r[0-8x]", choice):
            details = {"resume_profile": None if choice == "rx" else RESUME_VARIANT_IDS[int(choice[1:])]}
        elif choice in {"mm", "mp", "mx"}:
            details = {"method": {"mm": "manual", "mp": "prepare_assisted", "mx": None}[choice]}
        elif choice in {"vy", "vn", "vx"}:
            details = {"viable_offer": {"vy": True, "vn": False, "vx": None}[choice]}
        elif re.fullmatch(r"u[0-9]+", choice):
            kind, correction = "correction", int(choice[1:])
        else:
            raise ValueError("Unknown outcome action")
        attempt = store.record(attempt_id, kind, phase=phase, details=details, correct_event=correction,
                               request_key="tg:" + callback_id, expected_revision=int(revision))
    text, rows = menu(attempt, view)
    try:
        client.edit_message_text(chat_id=chat_id, message_id=message_id, text=text, buttons=rows, parse_mode=None)
    except TelegramMessageNotModifiedError:
        pass
    client.answer_callback_query(callback_id, text="Outcome saved" if view == "main" else "Optional confirmation")


def open_outcome_menu(*, source, external_id, chat_id, message_id, storage, client):
    if storage.get_message_ref(source=source, external_id=external_id, chat_id=chat_id) is None:
        raise ValueError("Vacancy is not delivered to this chat")
    attempt = storage.outcome_store().link(source, external_id)
    text, rows = menu(attempt)
    client.send_text_message(text, chat_id=chat_id, reply_to_message_id=message_id, buttons=rows)
