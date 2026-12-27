# Security

Please report security problems privately, not in a public issue. On GitHub, open the **Security** tab and choose **Report a vulnerability**.

This is a personal project, so there is no guaranteed response time. Only the latest version on `main` gets fixes.

If you run it yourself:

- Keep keys and tokens in `.env`, which Git ignores.
- Never open the voice service directly to the internet. Reach it over a private connection.
- Create the Cloudflare Access application before its address exists, and test that a second account is refused.
