"""
Access-control tests for the real (non-demo) dashboard.

The other suite runs in DEMO_MODE, where authentication is switched off on
purpose. These checks need it on, so they run the app in a child process with
DEMO_MODE=0 (the dashboard reads its mode once, at import). System actions are
stubbed in the child, so nothing here can reboot or restart anything.
"""
import json
import os
import subprocess
import sys
import textwrap

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

CHILD = textwrap.dedent(
    """
    import json, os, sys
    sys.path.insert(0, ROOT); sys.path.insert(0, os.path.join(ROOT, "dashboard"))
    import main
    from fastapi.testclient import TestClient

    main.save_settings = lambda s: None          # never touch settings.json
    calls = []
    main._run_action = lambda cmd, msg, level="warning": calls.append(cmd) or {"ok": True}

    client = TestClient(main.app)
    admin = main.create_session(main.DASHBOARD_USER)
    viewer = main.create_session("friend")
    out = {}

    def status(method, path, token=None, **kw):
        cookies = {"pi_session": token} if token else {}
        client.cookies.clear()
        return client.request(method, path, cookies=cookies, **kw).status_code

    admin_only = [
        ("POST", "/api/actions/reboot"),
        ("POST", "/api/actions/shutdown"),
        ("POST", "/api/actions/restart-dashboard"),
        ("POST", "/api/actions/restart-uptime-kuma"),
        ("POST", "/api/actions/restart-adguard-service"),
        ("POST", "/api/adguard/restart"),
        ("GET",  "/api/users"),
    ]
    out["anon"] = {p: status(m, p) for m, p in admin_only}
    out["viewer"] = {p: status(m, p, viewer) for m, p in admin_only}
    out["viewer_settings"] = status("POST", "/api/settings", viewer, json={"device_name": "x"})
    out["viewer_event"] = status("POST", "/api/events", viewer, json={"msg": "x"})
    out["viewer_stats"] = status("GET", "/api/stats", viewer)
    out["admin_reboot"] = status("POST", "/api/actions/reboot", admin)
    out["calls"] = calls

    client.cookies.clear()
    r = client.post("/api/settings", cookies={"pi_session": admin},
                    json={"refresh_interval": 0, "device_name": "Pi", "alert_cpu_temp": "hot"})
    out["settings"] = r.json()

    def ws(token=None, origin=None):
        headers = {"origin": origin} if origin else {}
        client.cookies.clear()
        if token:
            client.cookies.set("pi_session", token)
        try:
            with client.websocket_connect("/ws", headers=headers) as conn:
                return "open"
        except Exception:
            return "closed"
    out["ws_anon"] = ws()
    out["ws_bad_token"] = ws("not-a-session")
    out["ws_cross_site"] = ws(viewer, origin="https://evil.example")
    out["ws_viewer"] = ws(viewer, origin="http://testserver")

    def register(username, email, password="long-enough-pw"):
        client.cookies.clear()
        main._rl.clear()                         # the per-IP throttle is tested elsewhere
        r = client.post("/register", data={"username": username, "email": email,
                                             "password": password}, follow_redirects=False)
        return r.headers.get("location", str(r.status_code))
    out["reg_html_name"] = register("<b>x</b>", "a@example.com")
    out["reg_bad_email"] = register("alice", "a@example.com\\r\\nBcc: x@y.z")
    out["reg_ok"] = register("alice", "alice@example.com")

    print(json.dumps(out))
    """
)


def _run_child() -> dict:
    env = dict(os.environ, DEMO_MODE="0", DASHBOARD_USER="admin",
               DASHBOARD_PASS="correct-horse-battery", GMAIL_USER="", GMAIL_APP_PASS="")
    code = f"ROOT = {_ROOT!r}\n" + CHILD
    res = subprocess.run([sys.executable, "-c", code], env=env, cwd=_ROOT,
                         capture_output=True, text=True, timeout=120)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout.strip().splitlines()[-1])


RESULT = None


def result() -> dict:
    global RESULT
    if RESULT is None:
        RESULT = _run_child()
    return RESULT


def test_anonymous_callers_get_401_on_admin_endpoints():
    assert set(result()["anon"].values()) == {401}


def test_approved_non_admin_accounts_cannot_run_system_actions():
    assert set(result()["viewer"].values()) == {403}
    assert result()["viewer_settings"] == 403
    assert result()["viewer_event"] == 403
    assert result()["calls"] == [["sudo", "reboot"]]  # only the admin's request ran


def test_non_admin_accounts_can_still_watch_the_dashboard():
    assert result()["viewer_stats"] == 200


def test_settings_reject_out_of_range_and_wrong_types():
    s = result()["settings"]
    assert sorted(s["rejected"]) == ["alert_cpu_temp", "refresh_interval"]
    assert s["settings"]["device_name"] == "Pi"
    assert s["settings"]["refresh_interval"] != 0


def test_websocket_requires_a_session_from_this_origin():
    r = result()
    assert r["ws_anon"] == "closed"
    assert r["ws_bad_token"] == "closed"
    assert r["ws_cross_site"] == "closed"
    assert r["ws_viewer"] == "open"


def test_registration_rejects_markup_and_header_injection():
    r = result()
    assert r["reg_html_name"].endswith("e=invalid")
    assert r["reg_bad_email"].endswith("e=invalid")
    assert r["reg_ok"].endswith("success=1")
