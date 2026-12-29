"""Copy to credentials.py (git-ignored) and fill in.

Trakt: developer override only. The shipped Client ID is trakt.TRAKT_CLIENT_ID (public).
       Apps registered since Oct 2026 have no secret; leave TRAKT_CLIENT_SECRET empty.
TMDb:  optional built-in key so customers don't need their own.
       Shipping a key in a paid product needs a TMDb commercial license.
"""
TRAKT_CLIENT_ID = ""
TRAKT_CLIENT_SECRET = ""
TMDB_DEFAULT_KEY = ""
