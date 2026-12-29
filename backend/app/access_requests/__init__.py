# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Request access: the public form of the Forewarden site collects requests, account admins approve them (which sends a real invitation) or decline them.

    store        SQLite in the control directory: requests, their history, and per-day counters of what the public form did
    blocklist    the throwaway email domains the form refuses without saying so
    service      the public side: the timed form token, validation, the uniform answer
    decisions    the admin side: approve (through app.auth.invites), decline, delete, bulk
    purge        the retention scheduler

The routes are `app/routers/access_requests.py` (public) and `app/account/api_access_requests.py` (account admins). See backend/SECURITY.md, "Request access".
"""
