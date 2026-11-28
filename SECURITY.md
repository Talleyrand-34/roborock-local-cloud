# Security policy

## Reporting a vulnerability

Please **do not open a public issue** for a security problem. Use the
repository's private vulnerability reporting (GitHub's *Security → Report a
vulnerability*), and say what you found, how to reproduce it, and what you
think the impact is.

If private reporting is not available to you, open an issue that says only
that you want to talk about a security problem privately, and wait for a
reply.

## What is in scope

* `server/` — the vendored Roborock Local Server. For a bug in the protocol
  implementation itself, the upstream project is the right place:
  <https://github.com/Python-roborock/local_roborock_server>
* `cloud/` and `map/` — our own code
* the deploy scripts, in particular how they handle the certificate, the
  Cloudflare token and the account credentials

## How the deployment is meant to be safe

A few things are deliberate, and a change that undoes them is a regression:

* **The admin dashboard is password-protected** and the session is signed
  with a secret from `[admin] session_secret`. The password is stored as a
  `pbkdf2_sha256` hash, never in cleartext.
* **The MQTT broker is not exposed.** It listens on `127.0.0.1` and the
  public port is a TLS proxy in front of it.
* **The robot's MQTT password is not logged.** Current upstream releases log
  the CONNECT and AUTH packets by type and length only; older ones wrote
  the bytes, and those bytes contain the password. If you find credentials in
  a log, treat that log as a secret and delete it.
* **The Cloudflare token stays in a file** (`cloudflare_token_file`) and is
  handed to the ACME client through the environment, so it never appears on
  a command line. The server redacts it from its own log output.
* **The account tokens in `map/config.json`** make that file a secret: it is
  readable only by the service account.

## The credential in the wild

If a credential leaks: rotate it, then look at where it was. The Cloudflare
token can be scoped to one zone with `Zone → DNS → Edit` and
`Zone → Zone → Read` — nothing more. The MQTT and local keys are minted by
the stack and can be re-minted by re-onboarding the robot.
