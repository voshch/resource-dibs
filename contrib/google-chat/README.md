# Approve bookings in Google Chat

`dibs-google-chat` reads a Chat space every 30 s as an admin and turns replies such
as `approve 123` or `deny 123 overlaps the deadline runs` into inbox files for the
dashboard. The dashboard runs them as the person who wrote them.

1. Create a service account with domain-wide delegation for
   `https://www.googleapis.com/auth/chat.messages.readonly` and put its key in
   `/etc/dibs/google-chat-sa.json`, readable by root only.
2. Install `examples/google-chat.conf` in `/etc/dibs/` with `install -m 600`. Its
   webhook URL names the space, and anyone who can read the URL can post there.
   `NOTIFY_GOOGLE_SUBJECT` is a member of the space.
3. Write `/usr/local/sbin/dibs-chat-senders`, an executable that prints one JSON
   object of Google user id to local login. `null` marks someone without a login.
4. Install `dibs-google-chat` in `/usr/local/sbin`, the two units, and
   `python3-google-auth` with `python3-requests`. Set `"chat_commands": true` in
   `dashboard.json`.
