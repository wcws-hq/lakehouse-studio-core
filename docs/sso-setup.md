# SSO setup

Lakehouse Studio supports single sign-on through **OpenID Connect (OIDC)** and **SAML 2.0**. You can use both, and you can add any number of SAML connections. This page shows the settings that exist in the product and how to fill them in for Okta, Microsoft Entra ID, Google Workspace, Keycloak and any other provider.

Single sign-on only applies when sign-in is on (`LAKEHOUSE_AUTH=enabled`, see [Getting started](/help/getting-started)). With sign-in off there is one user and no sign-in page.

## Before you start

1. **Turn sign-in on** and create the workspace owner (first visit shows the setup page).
2. **Decide the public address.** The provider redirects the browser back to your API, so it needs the address that browsers really use. Set these before you copy any URL into the provider:
   * `LAKEHOUSE_API_PUBLIC_URL`: the address of the API as the browser sees it, for example `https://api.studio.example.com`. If it is not set, the address of the request is used, which is wrong behind a reverse proxy that changes the host name.
   * `LAKEHOUSE_PUBLIC_URL`: the web app address, used for redirects after sign-in.
   * `LAKEHOUSE_ORIGINS`: the exact browser origin(s) of the web app, for example `https://studio.example.com`.
   * `LAKEHOUSE_COOKIE_SECURE=1` when TLS ends at a proxy and the public URL is not https.
3. **Use https.** An OIDC issuer must use https (plain http is accepted only for localhost). The SAML metadata URL must be https unless `LAKEHOUSE_SAML_ALLOW_PRIVATE_HOSTS=1` is set.
4. **For SAML, install `xmlsec1`** on the server. It verifies XML signatures. macOS: `brew install xmlsec1`. Debian and Ubuntu: `apt install xmlsec1`. Without it a SAML connection cannot be enabled, and the page says so.
5. **Create the roles and groups** you want to map (Settings, Identity and access), because the mapping tables only accept names that exist.

The settings live under **Settings, Workspace settings, Security, Authentication** (the Security page has a *Manage* button for it). The page has three sections: *Single sign-on with OpenID Connect*, *Single sign-on with SAML 2.0* and *Local passwords*. Changing them needs the account admin role, because single sign-on applies to every workspace; with the `admin.manage` permission you can read them.

## How people are matched to accounts

Both protocols share the same rules after the provider has proven who someone is:

* **Allowed email domains**: if you list domains, only addresses at those domains can sign in for the first time and get an account. An identity that is already linked keeps working. Empty allows any domain.
* **First sign-in**: if no account is linked to this provider identity, an existing user with the same email is attached **only if the provider vouches for the address** (OIDC: `email_verified` is true; SAML: the connection setting *Attach to an existing user with the same email address*). Otherwise a new user is created when *Create a user on first sign-in* is on. When it is off and no account exists, the person is told to ask an admin.
* **Disabled accounts** cannot sign in.
* **Roles and groups** follow the provider for the names you map. Roles and groups that you assigned by hand and that are not in the mapping are kept. A person who matches no mapping gets the **default role** (Viewer unless you change it). The last administrator is never demoted.
* **Managed access**: roles and group memberships that come from the provider are marked `sso` and cannot be removed by hand, while manual ones stay manual. Workspace scope assignments (Settings, Environments, Access) apply on top, and a deny assignment still wins. See the [security guide](/help/security-guide#access-control-roles-and-assignments).
* **Linked accounts**: a signed-in user can attach the OIDC account under Profile, Linked accounts. This also solves the case where the provider does not verify email addresses.
* **Second factors**: SSO users rely on the provider's own second factor. The account-wide *Require a second factor* policy does not apply to them.

## OpenID Connect

Lakehouse Studio uses the authorization code flow with PKCE (S256), `state` and a `nonce`. It reads the provider's discovery document at `<issuer>/.well-known/openid-configuration`, and verifies the ID token signature (RS, PS or ES algorithms, never HS), issuer, audience, expiry and nonce.

### The redirect URI

Register this address with the provider as an allowed redirect URI. The page shows it with a copy button:

```
<api>/api/auth/oidc/callback
```

`<api>` is `LAKEHOUSE_API_PUBLIC_URL` or the address of the request, for example `https://api.studio.example.com/api/auth/oidc/callback`. The match must be exact.

### Settings reference

| Field | Meaning |
| --- | --- |
| Enable single sign-on | Shows the button on the sign-in page. Needs issuer, client ID and client secret. |
| Button label | Shown as *Continue with* this name. |
| Issuer URL | The provider's issuer. It must match the `issuer` in the discovery document exactly (a trailing slash is ignored). |
| Client ID, Client secret | From the provider. The secret is stored on the server and never shown again. Leave it empty to keep the stored one. |
| Scopes | Default `openid email profile`. Add `groups` or whatever your provider needs to send groups. |
| Groups claim | The ID token claim that lists the user's groups. Default `groups`. A string is split on spaces and commas, a list is used as it is. |
| Allowed email domains | Comma separated. Empty allows any domain. |
| Create a user on first sign-in | See above. |
| Default role | Given to people who match no role mapping. |
| Role mapping | Provider group name, then a Lakehouse role. Names are compared in lower case. Roles named here follow the provider on every sign-in. |
| Group mapping | Provider group name, then a Lakehouse group. Membership of the groups named here follows the provider. |

**Test connection** fetches the discovery document for the issuer you typed and warns when it does not advertise PKCE S256.

The client authentication method is `client_secret_post`, so register the client as a confidential client that accepts a secret in the request body. The email of the user is the `email` claim, or `preferred_username` when there is none. If the ID token has no email, the user info endpoint is asked.

### Okta (OpenID Connect)

1. In the Okta admin console open **Applications, Create App Integration**, choose **OIDC - OpenID Connect** and **Web Application**.
2. Under **Sign-in redirect URIs** enter the redirect URI above. Allow the **Authorization Code** grant. Assign the app to the people or groups who may sign in.
3. Copy **Client ID** and **Client secret**.
4. Issuer URL: `https://<your-org>.okta.com` for the org authorization server, or `https://<your-org>.okta.com/oauth2/default` for the default custom authorization server. The issuer must match what Okta returns in its discovery document.
5. For groups, open **Sign On** (or the authorization server's **Claims**) and add a claim named `groups` of type *Groups* with a filter such as *Matches regex* `.*`. Add `groups` to the scopes in Lakehouse Studio.
6. Fill the role and group mapping with the Okta group names.

### Microsoft Entra ID (OpenID Connect)

1. In the Entra admin center go to **App registrations, New registration**. Choose a single tenant (or the audience you need). Under **Redirect URI** choose **Web** and enter the redirect URI above.
2. Under **Certificates & secrets** create a client secret and copy its **value** (not the ID). Copy the **Application (client) ID**.
3. Issuer URL: `https://login.microsoftonline.com/<tenant-id>/v2.0`.
4. Entra often returns no `email` claim and never sets `email_verified`. The username (`preferred_username`) is used as the email in that case. Because the address is not verified, an **existing** local user with the same address is not linked automatically. Either let the first sign-in create the user, or have that user sign in locally and attach the account under Profile, Linked accounts. Adding the optional `email` claim under **Token configuration** gives the right address, but it is still not marked as verified.
5. For groups, under **Token configuration** add a **groups claim**. Entra sends group object IDs (GUIDs) unless you configure names, so write the **object IDs** as the keys of the role and group mapping (they are compared in lower case). For users in many groups Entra may send an overage indicator instead of a list. Use *Groups assigned to the application* to keep the list short.

### Google Workspace (OpenID Connect)

1. In the Google Cloud console create an **OAuth client ID** of type **Web application** (after configuring the consent screen for your organisation). Under **Authorized redirect URIs** enter the redirect URI above.
2. Issuer URL: `https://accounts.google.com`.
3. Set **Allowed email domains** to your Workspace domain so only your people can sign in. Google verifies email addresses, so existing users with the same address are linked.
4. Google's ID token does not carry Workspace groups. Leave the mappings empty and use the default role, or use SAML (below) if you need group based roles.

### Keycloak (OpenID Connect)

1. In the realm, create a client with **Client authentication** on (confidential) and the **Standard flow** enabled. Add the redirect URI above under **Valid redirect URIs**.
2. Copy the secret from the client's **Credentials** tab.
3. Issuer URL: `https://<host>/realms/<realm>` (older versions: `https://<host>/auth/realms/<realm>`).
4. For groups, add a mapper of type **Group Membership** to the client's dedicated scope, with token claim name `groups`, *Add to ID token* on, and *Full group path* off if you want plain group names.

### Other OpenID Connect providers

Any provider works if its discovery document has `issuer`, `authorization_endpoint`, `token_endpoint` and `jwks_uri`, it signs ID tokens with an RS, PS or ES algorithm, it supports PKCE S256 and `client_secret_post`, and the redirect URI can be registered exactly. Enter the issuer, client ID and secret, and use **Test connection**.

## SAML 2.0

Lakehouse Studio acts as the **service provider**. Add one connection per identity provider under *Single sign-on with SAML 2.0*, **Add SAML connection**.

### Connection settings

| Field | Meaning |
| --- | --- |
| Button label | Shown on the sign-in page as *Sign in with* this name. |
| Provider | Okta, Microsoft Entra ID, Google Workspace, OneLogin, Ping Identity, AD FS, Keycloak or Other. This only changes the hints shown. |
| Metadata URL | Fetched by the server over https. Private, loopback and link-local addresses are refused (see `LAKEHOUSE_SAML_ALLOW_PRIVATE_HOSTS`). The response is limited to 1 MiB. |
| Metadata XML | Paste the file instead of using a URL. |
| IdP entity ID, Single sign-on URL, SSO binding | From the metadata, or type them. Binding is HTTP-Redirect or HTTP-POST. |
| Single logout URL, SLO binding | Optional. |
| Signing certificate(s) | One or more X.509 certificates of the provider (PEM or base64). More than one lets you roll certificates. |
| NameID format | Email address (default), Persistent, Unspecified or Transient (transient needs an email attribute). |
| Service provider entity ID override | Leave empty unless the provider demands a specific audience. |
| Sign authentication and logout requests | Gives the provider the signing certificate of this installation. |
| Allow sign-in started at the identity provider | IdP-initiated login. Off is safer, because no request is matched to the response. |
| Accept unsigned responses and assertions | Not recommended. Anyone who can reach the sign-in endpoint could forge an assertion. |
| Attribute mapping | Names of the email, name and groups attributes as the provider sends them. |
| Allowed email domains | People at these domains are sent to this provider from the sign-in page, and only these domains may be created. A domain can belong to one enabled connection. |
| Create a user on first sign-in, Attach to an existing user | See above. |
| Default role, role mapping, group mapping | As for OpenID Connect. Group values are compared in lower case. |
| Enable this connection | Needs the IdP entity ID, the SSO URL and at least one certificate. |

After you save, the connection shows the values to give your provider (each has a copy button, and you can copy or download the service provider metadata XML):

| Value | Address |
| --- | --- |
| Entity ID (audience) | `<api>/api/auth/saml/<id>/metadata`, or your override |
| ACS URL (HTTP-POST) | `<api>/api/auth/saml/<id>/acs` |
| Single logout URL | `<api>/api/auth/saml/<id>/slo` (Redirect and POST) |
| NameID format | As chosen, by default `urn:oasis:names:tc:SAML:1.1:nameid-format:emailAddress` |
| Sign-in link | `<api>/api/auth/saml/<id>/login` |

`<api>` is the same public API address as for OIDC, and `<id>` is the identifier of the connection. The service provider signing certificate is one self-signed pair per installation. Use **Rotate signing certificate** to replace it. It matters only if you sign requests.

### Attribute mapping and defaults

If you leave the attribute names empty, these are detected: email (`email`, `mail`, `emailaddress` and the Microsoft, LDAP and OID forms), name (`displayName`, `name`, `cn`, or first plus last name) and groups (`groups`, `group`, `memberOf`, `roles` and the Microsoft group claim). If no email attribute is present and the NameID looks like an email address, the NameID is used. Set the names yourself if your provider uses something else.

### What is checked at sign-in

Before a session exists, the response must be signed (unless the connection allows otherwise) and verified with only the certificates of that connection. The server also checks the issuer, the destination, the audience, the `InResponseTo` of the request, the recipient, the validity window (with 60 seconds of clock skew), that the assertion has not been used before, and that the XML has no DOCTYPE or duplicate ids. A failure shows a message on the sign-in page and is written to the audit log. Keep the server clock correct.

### Okta (SAML)

1. **Applications, Create App Integration, SAML 2.0**.
2. **Single sign-on URL**: the ACS URL. Tick *Use this for Recipient URL and Destination URL*. **Audience URI (SP Entity ID)**: the entity ID. **Name ID format**: *EmailAddress*. **Application username**: *Email*.
3. **Attribute statements**: `email` = `user.email`, `displayName` = `user.displayName`. **Group attribute statements**: name `groups`, filter as needed.
4. After saving, on the **Sign On** tab copy the **Metadata URL** and paste it into the connection (or use the XML). Assign people or groups to the app.

### Microsoft Entra ID (SAML)

1. **Enterprise applications, New application, Create your own application**, choose *Integrate any other application you don't find in the gallery*, then **Single sign-on, SAML**.
2. **Basic SAML Configuration**: **Identifier (Entity ID)** = the entity ID, **Reply URL (Assertion Consumer Service URL)** = the ACS URL, **Logout URL** = the SLO URL.
3. **Attributes & claims**: the defaults send the email address and name claims that Lakehouse Studio recognises. To send groups, add a **groups claim** (the default is the object ID of each group, so the mapping keys are GUIDs in lower case).
4. Copy the **App Federation Metadata Url** from **SAML Certificates** into the connection. Assign users and groups under **Users and groups**.

### Google Workspace (SAML)

1. In the Admin console go to **Apps, Web and mobile apps, Add app, Add custom SAML app**.
2. Google offers metadata as a **download** (there is no URL to fetch). Download it and paste the XML into the connection, or copy the IdP entity ID, SSO URL and certificate by hand.
3. **Service provider details**: **ACS URL** and **Entity ID** from above. **Name ID format**: *EMAIL*, **Name ID**: *Basic Information, Primary email*.
4. **Attribute mapping**: map *Group membership* to an app attribute named `groups` (choose the Workspace groups to send), and the name fields if you want display names.
5. Turn the app **ON for everyone** or for the organizational units that need it.

### Keycloak (SAML)

1. In the realm create a client of type **SAML**. **Client ID** = the entity ID. Add the ACS URL under **Valid redirect URIs** and set it as the **Master SAML Processing URL**. Set **Name ID format** to *email* and **Sign assertions** on.
2. Keep **Client signature required** off, unless you enable *Sign authentication and logout requests* in the connection and upload its certificate to the client.
3. Add a mapper to send groups, for example **Group list** with attribute name `groups`, and optionally mappers for email and display name.
4. Import `https://<host>/realms/<realm>/protocol/saml/descriptor` as the metadata URL.

### Other SAML providers

Create a SAML 2.0 application at the provider. Give it the ACS URL, the entity ID and the NameID format, make the provider sign the assertion or the response (and import its signing certificate), send an email address (as NameID or an attribute) and optionally groups, then import the provider's metadata URL or XML. Artifact and SOAP bindings, encrypted assertions, SCIM provisioning and automatic metadata refresh are not supported. Use *Refresh from metadata URL* on the connection after the provider rotates its certificate.

## Signing in

The sign-in page shows a button per enabled provider. Typing an email address whose domain is listed on a SAML connection sends the person straight to that provider. With IdP-initiated sign-in on, the provider's start page can open the workspace directly, and the relay state selects only a local path.

**Single logout** is best effort. Signing out here ends the local session and then sends the provider a logout request. A logout request from the provider ends that person's SAML sessions here, and must be signed by the provider.

## Troubleshooting

| Symptom | Likely cause |
| --- | --- |
| Provider says the redirect or reply URL does not match | The address in the provider differs from the one the page shows, usually because `LAKEHOUSE_API_PUBLIC_URL` is not set to the public address. Fix the variable, restart, copy the URL again. |
| "The provider reports issuer ... which does not match" | The issuer URL differs from the one in the provider's discovery document (for example a missing `/v2.0` or a custom authorization server path). |
| "The ID token could not be verified" | Wrong client ID, clock skew of more than a minute, or an issuer mismatch. |
| "The provider has not verified the address, so it cannot be linked" | An existing user has the same email but the provider does not mark it verified. Link the account under Profile, Linked accounts, or enable the SAML option to attach existing users. |
| "The provider did not return an email address" | Add the email scope or claim (OIDC) or an email attribute or email NameID (SAML). |
| "The xmlsec1 program is not installed" | Install `xmlsec1` and restart. |
| "The response is not signed" | Configure the provider to sign the assertion or the response, and import its certificate. |
| "The assertion was issued for a different audience" | The provider's audience does not match the entity ID. Copy the value from the connection, or set the override. |
| "The assertion is not valid yet" or "has expired" | The clocks of the server and the provider differ. |
| "This assertion was already used" | A response was submitted twice, for example by refreshing the page after the sign-in. Start again from the sign-in page. |
| "A domain can belong to one enabled connection" | Two enabled connections list the same domain. |
| Everyone gets the default role | The mapping keys do not match the group values the provider sends. Compare them in lower case, and for Entra use object IDs. |

Last resort if you locked yourself out: from a shell on the server, `cd backend && .venv/bin/python -m app.auth.recover` sets a new password for the owner, see [Operations](/help/operations).
