"""Test safety: runs before any test imports the app.

No pytest run may reach real Firestore or send data to Gemini, so the emulator
host is always set (which stops config.py loading the service account key) and
Gemini is switched off. If no emulator is running, Firestore calls simply fail.
"""

import os
import tempfile

# Some tests wipe the whole emulator, so they get their own on 8099 and never the app's
# emulator on 8080, which holds the real exams. Start it with:
#   firebase emulators:start --only firestore  (on port 8099), or the java jar with --port 8099
os.environ["FIRESTORE_EMULATOR_HOST"] = (
    os.environ.get("AUTOGRAD_TEST_EMULATOR_HOST", "").strip() or "127.0.0.1:8099"
)
if os.environ["FIRESTORE_EMULATOR_HOST"].rsplit(":", 1)[-1] == "8080":
    raise RuntimeError("Tests must not use the emulator on 8080: it holds the app's real data.")
os.environ["AUTOGRAD_BLOCK_REAL_GEMINI"] = "1"
# Sign-in is through Firebase accounts. Tests make signed sessions directly and never call Firebase.
os.environ["FIREBASE_WEB_API_KEY"] = "test-web-api-key"
os.environ["FIREBASE_PROJECT_ID"] = "demo-autograde-tests"
# Exams the tests store directly have no owner record: they belong to the test teacher.
TEST_EMAIL = "teacher@test.local"
os.environ["OLD_EXAMS_OWNER_EMAIL"] = TEST_EMAIL
# Sample answers are a few words long; the length tests switch the check on themselves.
os.environ["GEMINI_WORDS_PER_MARK"] = "0"
# Tests never touch the real call log, daily count, queue or stored sheets.
_TEST_DATA = tempfile.mkdtemp(prefix="autograd-tests-")
os.environ["QUEUE_DATA_DIR"] = _TEST_DATA
os.environ["GEMINI_USAGE_DIR"] = _TEST_DATA


def signed_in_client(uid: str = "test-teacher", email: str = TEST_EMAIL):
    """A client for the full app, signed in to this account."""
    from fastapi.testclient import TestClient

    import main
    from services import teacher_auth

    session = teacher_auth.new_session(teacher_auth.Teacher(uid=uid, email=email))
    return TestClient(main.app, cookies={teacher_auth.COOKIE_NAME: session})


import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _signed_in_teacher():
    """Route functions called directly, not over HTTP, run as the test teacher."""
    from services import teacher_auth

    token = teacher_auth.current_teacher.set(teacher_auth.Teacher(uid="test-teacher", email=TEST_EMAIL))
    yield
    teacher_auth.current_teacher.reset(token)
