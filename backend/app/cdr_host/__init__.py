"""CDR Analysis host side: keys, the sidecar supervisor and the session cookie.

The CDR code itself (three internal APIs) lives in backend/cdr/. Nothing in this package is reachable by the browser directly;
the routes are app/api/cdr_session.py, app/api/cdr_proxy.py and app/api/cdr_ui.py.
"""
