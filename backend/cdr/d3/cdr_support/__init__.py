"""CDR-HOST: helpers that the reference stack imported from D3's test packages (`tests.*`), vendored here so the
runtime never imports `tests`, plus the dynamic access adapters used by runner/run_d3.py.

Only importable inside the D3 process (needs `app` and `dev_only` of the vendored D3 backend on sys.path).
"""
