# Sign-in and account lifecycle

How people get into Lakehouse Studio and how their accounts are created, secured and ended. Administrators set the rules under **Account console, Settings**; everyone manages their own sessions under **Settings, User, Sessions**. For the security model behind it see the [security guide](/help/security-guide); for identity providers see [SSO setup](/help/sso-setup).

## First-run setup

With sign-in on and no owner password yet, the web app opens the **setup wizard** at `/setup`. From a browser on the server itself no code is needed. From any other machine, or behind a reverse proxy, enter the **setup code**: the contents of the file `setup_code` in the control directory (the server log names the path) or the value of `LAKEHOUSE_SETUP_CODE`. The code works until the owner is created and the file is then deleted, so the wizard cannot be started twice.

You change your sign-in email later under **Settings, User, Profile**. With a mail server a confirmation link goes to the new address and the change happens when you open it while signed in; without one the change is made at once. Either way your password is asked, your other sessions are signed out, and the old address is told. Everything the old email owned follows you: roles, group memberships, API tokens, passwords, second factors and the objects you created keep working. Past audit entries keep the name you had when they were written, and each still carries your account id.

The wizard continues after the owner is created, and the owner can finish or skip it from any step:

1. **Owner**: your full name, your own email (the address you sign in with) and a password, with the strength meter. The email is checked and lower-cased, must not belong to another account, and cannot be a `localhost`, `.local` or `.invalid` name. Setup is one time only: once an owner exists the page answers 409.
2. **Organization**: organization name, product name, accent color, welcome message, support contact, terms and privacy links and a logo. These show on the sign-in page.
3. **Sign-in methods**: password, passkeys, require two-step verification, the password policy and how long a trusted device stays trusted.
4. **Two-step verification** for the owner: authenticator app, recovery codes (copy or download).
5. **Single sign-on**: a shortcut to Settings, Authentication.
6. **Email**: the account mail server, with a test message.
7. **Summary**.

## The sign-in page

Email first. Entering an address whose domain belongs to a SAML or OpenID Connect provider goes straight to that provider; anything else asks for a password. The page also offers **Continue with** buttons for each provider, **Use a passkey**, and passkey autofill in the email field. The last method used is remembered in the browser and marked. Failure messages never say whether an account exists. After too many wrong attempts the form shows a countdown (the server's `Retry-After`) and unlocks by itself.

A password sign-in for a person with a second factor asks for an authenticator code, a recovery code or a passkey. **Trust this device** (when the account allows it) skips the second factor on that browser until the trust period ends, the person revokes it, changes their password or loses their second factors. The trust cookie is signed, bound to the person and checked against a stored secret.

A **passkey sign-in** replaces both password and second factor: the passkey proves the device and, because user verification is required, the person. Passkeys registered before this release work as second factors; register them again (Profile, Security) to use them for sign-in from the autofill list.

The sign-in page, invitation page and password reset pages show the account's **branding**. The logo is re-encoded by the server (PNG, JPEG or WebP in, a PNG of at most 512 pixels out); SVG is not accepted.

## Inviting people

**Account console, Users, Invite users.** Enter one or several emails, or paste or upload a CSV (`email[,role][,group][,workspace]`, names separated by `;`, up to 200 rows), and choose roles, groups, workspaces (account admins) and an expiry (1 to 30 days, default 7). Each invitation is a single-use link; only its hash is stored. Roles and groups on an invitation apply in every workspace, so issuing one needs the account admin role or `identity.manage` at account scope, and nothing beyond what you hold yourself. The same check runs again when the invitation is accepted: if the inviter has lost the role, was deactivated or was deleted, the invitation is revoked and nothing is granted. A workspace administrator can invite people without roles and assign roles in the workspace afterwards.

* With an email server set up (Account console, Settings, Email) the link is mailed. Without one, or when sending fails, the dialog shows the link so you can pass it on yourself.
* The **Invitations** tab lists pending, accepted, expired and revoked invitations. **Resend** makes a new link (the old one stops working) and a new expiry; **Revoke** ends a pending one.
* The invited person opens the link, sets a password (the same rules as everywhere) or continues with their provider, and the account is created with the roles, groups and workspaces you chose. Provider sign-ins apply the invitation on the first sign-in, even when automatic account creation is off.
* An address that already has an account cannot be invited.

To create and end accounts from a script or an identity provider instead, use the [SCIM API](/help/scim): the same guards, approvals and audit events as this page.

## Asking for access

When an account admin has turned it on, the public site and the sign-in page offer **Request access**: a short form with name, work email, company and optional details. Open self-signup stays off, so submitting only sends a request to the account admins. The page always answers the same way ("If your request fits, an administrator will email you"), whether or not the address already has an account. An admin then approves, which emails an invitation with the default role and no group or workspace (follow it as under Inviting people), or declines, optionally with a message. If nothing arrives, ask your administrator. See [Access requests](/help/access-requests).

## Passwords

The account policy (Account console, Settings) sets the minimum length (default 12), an optional complexity rule (three of four character types), how many earlier passwords cannot be reused (default 3) and an optional breached-password check. Independent of the settings, a password is refused when it is on the built-in list of very common passwords, trivially guessable (runs, repeats, keyboard walks), or made of the person's own name or email. The strength meter and these checks run on the server, in memory, with no outside call.

The **breached-password check** is off by default. When turned on, the server sends the first five characters of the SHA-1 hash of a new password to the Have I Been Pwned range service (k-anonymity: the password and the full hash never leave). If the service cannot be reached the password is accepted.

* **Forgot password**: the sign-in page links to it when an email server exists. The page always answers the same way, and a reset link is mailed only to an active account with a local password. The link works once, for 30 minutes; only the newest link works; asking more than three times in ten minutes for one address is ignored silently and one address may ask ten times in ten minutes. A reset ends every session and trusted device; a second factor, if any, is still asked at the next sign-in.
* **Without an email server**: an administrator can create a reset link for a user (Users, the person, Create password reset link) and hand it over. The owner and the account admins can be reset only by the owner, and nobody resets their own password or second factor this way (use Profile). An administrator reset also signs the person out everywhere and ends their trusted devices.
* **Required change**: an administrator can require a new password at the next sign-in. A password set by an administrator always requires it.
* **Change password**: Account menu, Change password.

## Sessions

Account menu, **Sessions** lists where you are signed in (browser and system, address, method, last active), signs one out or all others, signs out everywhere, and lists trusted devices and your recent sign-ins. Signing a session out ends it at once: its next request is answered 401 and that browser shows the sign-in prompt.

The account's **idle** and **absolute** limits (Settings) are shown to the page. The idle clock moves while you work (the page sends a heartbeat at most once a minute while you click, type or scroll, and any request that changes something counts); background reads do not. Two minutes before a limit a toast offers **Stay signed in**. When a session ends the page keeps what is on screen and asks you to sign in again in a dialog, so unsaved work in the tab is not lost.

A sign-in from a browser the account has not used before raises an in-app notice in your other sessions and, when an email server exists, an email.

## Choosing a workspace

A person with several workspaces sees the **workspace picker** after signing in: a card per workspace with its color, their role there, the last visit and a default marker. **Remember my choice** opens that workspace directly next time. A link opened while signed out returns to the same page after sign-in (the `next` address is always checked to be a path on this site). Single sign-on returns through the sign-in page too, so it goes through the same steps (picker, default workspace, no access) before it reaches that page. Account admins also see **Account console**. A person with no workspace sees a **no access** page that names the account admins and the support contact.

## Service principals

A service principal has no password, no second factor and no reset link: it cannot use the sign-in page. Automation reaches the API as a service principal in one of two ways, both set up by an administrator under Settings, Identity and access, Service principals:

* **An API token** (`lks_...`), created for it (*Access tokens* on its page): a long-lived bearer credential with chosen scopes.
* **OAuth client credentials**: up to five *OAuth secrets* (shown once, up to 730 days) and the **client ID** (the application ID). The script posts them to `/oidc/v1/token` and receives an access token that lasts one hour, which the `lakehouse` SDK and command line fetch and renew by themselves (`LAKEHOUSE_CLIENT_ID`, `LAKEHOUSE_CLIENT_SECRET`, see `docs/sdk-cli.md`). Revoking a secret or switching the service principal off ends its access tokens at once.

Neither can create tokens or secrets: that needs a browser session. How the OAuth endpoint, its limits and its scope map work is in [Security guide](/help/security-guide#oauth-for-service-principals).

## Where to look when something is wrong

| What happened | Check |
| --- | --- |
| Locked out | Wait for the countdown (10 minutes after the last of 8 wrong passwords from one address). Strangers guessing from many addresses cannot lock you out of the addresses you signed in from during the last 30 days, but a password change makes every address new again. From the server: `python -m app.auth.recover`. |
| A visitor says their request got no answer | Requests are reviewed by hand. Check Account console, Access requests, and see [Access requests](/help/access-requests#troubleshooting). |
| An invitation link says it is no longer valid | It was used, revoked, replaced by a resend or expired. Resend it. |
| No reset emails arrive | Settings, Email: send a test message. The Audit log shows `auth.password.forgot` with `emailed` true or false. |
| A person cannot sign in with a password | Settings, Sign-in methods: password sign-in may be turned off (the owner can always use a password). |
