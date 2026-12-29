# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Email domains the public request-access form quietly refuses: throwaway-mailbox services and addresses that are obviously not a person's work email.

One module, one list. The form answers the same 202 for a blocked address as for any other (see `app.access_requests.service`), so a blocked sender learns nothing,
and nothing is stored or announced. The list is deliberately short and exact: a service not on it is simply handled by the administrator's approval, which is the
real gate. Match is the domain itself or any subdomain of it."""

DISPOSABLE_DOMAINS: frozenset[str] = frozenset({
    # throwaway mailbox services
    "mailinator.com", "guerrillamail.com", "guerrillamail.net", "guerrillamail.org", "guerrillamail.biz", "guerrillamail.de", "guerrillamailblock.com", "sharklasers.com",
    "grr.la", "spam4.me", "10minutemail.com", "10minutemail.net", "10minemail.com", "20minutemail.com", "tempmail.com", "temp-mail.org", "temp-mail.io", "tempmail.net",
    "tempmailo.com", "tempr.email", "tempinbox.com", "throwawaymail.com", "trashmail.com", "trashmail.net", "trashmail.de", "trash-mail.com", "yopmail.com", "yopmail.net",
    "yopmail.fr", "getnada.com", "nada.email", "dispostable.com", "maildrop.cc", "mailnesia.com", "mailcatch.com", "mintemail.com", "mohmal.com", "emailondeck.com",
    "fakeinbox.com", "fakemail.net", "fakemailgenerator.com", "mytemp.email", "moakt.com", "mailtemp.net", "burnermail.io", "anonaddy.me", "33mail.com", "spamgourmet.com",
    "getairmail.com", "inboxkitten.com", "mail.tm", "mail7.io", "harakirimail.com", "emailfake.com", "email-fake.com", "tmpmail.org", "tmpmail.net", "tmail.ws",
    "dropmail.me", "jetable.org", "meltmail.com", "mailforspam.com", "spambox.us", "spamex.com", "spamfree24.org", "tempail.com", "temporary-mail.net", "discard.email",
    "discardmail.com", "mailnull.com", "mytrashmail.com", "nospamfor.us", "owlymail.com", "receiveee.com", "rmqkr.net", "soon.it", "wegwerfmail.de", "wegwerfmail.net",
    "wegwerfmail.org", "einrot.com", "cuvox.de", "dayrep.com", "armyspy.com", "fleckens.hu", "gustr.com", "jourrapide.com", "rhyta.com", "superrito.com", "teleworm.us",
    "ephemail.net", "easytrashmail.com", "crazymailing.com", "guerrillamail.info", "linshiyouxiang.net", "luxusmail.org", "mailbox.in.ua", "yomail.info", "zetmail.com",
    # names that are never a person's mailbox
    "example.com", "example.net", "example.org", "test.com", "test.org", "test.net", "localhost.com", "noemail.com", "nomail.com", "invalid.com", "fake.com", "fakeemail.com",
})


def is_blocked(domain: str) -> bool:
    """True when `domain` (lower case) is on the list or is a subdomain of an entry."""
    parts = domain.strip(".").split(".")
    return any(".".join(parts[i:]) in DISPOSABLE_DOMAINS for i in range(len(parts)))
