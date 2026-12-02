"""CDR Analysis host side: keys, the provisioner and the session cookie.

The CDR code itself (import, analytics and location, one package) lives in app/cdr/. Nothing in this package is reachable by the browser directly;
the routes are app/api/cdr_session.py and app/api/cdr_ui.py.
"""
