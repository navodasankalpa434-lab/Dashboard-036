Glory FF Dashboard

Deploy these six files: app.py, extras.py, more.py, requirements.txt, Procfile, README_DEPLOY.txt.

Deployment
1. Upload the six files to your host (same way as the ShadowXcheatZz dashboard).
2. Set these environment variables in your hosting settings. Never paste keys into app.py or into chat:
   - FFGLORY_API_KEY  = your FFGlory account API key (required)
   - ADMIN_USER / ADMIN_PASS = first admin login
   - DB_PATH = path on a persistent disk/volume (recommended, see below)
3. Restart / redeploy the app.
4. Sign in as admin, open Admin > Prices, set the reseller price and customer price (Rs) for each.
5. Open Admin > Settings and set the store name and your dashboard link. Both are printed on invoices.

Database note
- This app uses SQLite. Keep DB_PATH on a persistent volume, otherwise accounts, wallets and orders are lost when the host restarts.
- Hosts with a temporary disk (for example Heroku without an add-on) erase the database about once a day. Use a persistent disk or ask for the Postgres version.

Features
- Login screen with a Register button. Register asks for username, email, password and confirm password. New accounts are customers.
- Roles: admin, reseller, customer. Admin can change a customer to a reseller (and back) in Admin > Users. The user is signed out and signs in again.
- Two prices per region: reseller price and customer price.
- Home: My Active Groups with status, glory, bots, Restart, Stop, Details, Copy (guild name + guild ID) and Invoice. Admin also sees every user's groups and can Delete.
- Buy: choose a region, enter the Guild ID, Buy & Launch. After 10 seconds the group list refreshes by itself (no page reload).
- Find: search your own groups by guild name or guild ID.
- Invoice download: seller, server, bots, guild name, guild ID, group ID and dashboard link.
- Admin: FFGlory credits, all groups, prices, users, wallet add/remove, coupons (create/cancel), activity, settings.

Security notes
- Passwords are stored as hashes only.
- Registration is open to anyone with the link. Add a sign-up limit if spam appears.
- The server keeps one worker so the purchase lock works and a wallet cannot be charged twice.
