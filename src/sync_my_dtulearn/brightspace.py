import requests

BASE_URL = "https://learn.inside.dtu.dk"
API_VERSIONS = {"lp": "1.45", "le": "1.47"}
ENROLLMENTS_URL = f"{BASE_URL}/d2l/api/lp/{API_VERSIONS['lp']}/enrollments/myenrollments/?orgUnitTypeId=3"

def create_authenticated_session(load_session_cookies):
    cookies = load_session_cookies()
    if not cookies:
        return None, "No active session found. Please click 'Log In to DTU Learn' first."

    session = requests.Session()
    session.cookies.update(cookies)
    session.headers.update({
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Accept": "application/json, text/plain, */*",
    })
    return session, None

def get_enrolled_courses(session, timeout):
    try:
        resp = session.get(ENROLLMENTS_URL, timeout=timeout)
        if resp.status_code == 200:
            return resp.json().get("Items", []), None

        if resp.status_code in (401, 403):
            return None, "Session expired. Please click 'Log In to DTU Learn' to re-authenticate."
        return None, f"Authentication check failed (HTTP {resp.status_code})."
    except requests.exceptions.Timeout:
        return None, "Connection timed out. Please check your internet connection and retry."
    except Exception as e:
        return None, f"Network error while retrieving enrolled courses: {e}"

def get_authenticated_session(load_session_cookies):
    session, err = create_authenticated_session(load_session_cookies)
    if not session:
        return None, err

    _, err = get_enrolled_courses(session, timeout=6)
    if err:
        return None, err
    return session, None
