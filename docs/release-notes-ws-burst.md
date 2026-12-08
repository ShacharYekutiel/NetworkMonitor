# Release notes — open screens stay connected during large outages

**What was wrong.** When many things changed status at the same moment, every open NetworkMonitor screen lost
its live connection — exactly when the screens matter most. The typical case: a core switch goes down and the
devices behind it are marked *unreachable* all at once. With more than about 500 affected sensors (for example
20 access switches with 26 monitored ports each behind one core) every browser tab and wall screen was
disconnected, showed *Offline* for a few seconds, then reconnected; some lists (notably the event log) stayed
out of date until the page was reloaded.

**What changes.**

- Screens stay connected through such bursts. When the server has more updates for a screen than it can send at
  once, it keeps only the newest state of each sensor, device and group instead of every intermediate one.
- If a screen still falls too far behind, the server tells it to catch up instead of disconnecting it. The
  connection indicator in the header then shows **Catching up…** (amber) for a moment while the screen reloads
  what it shows — tree, dashboard, lists, the event log, incidents, logs — and then returns to **Live**.
- After any reconnect (network glitch, server restart) a screen now reloads everything it shows, including the
  event log, incidents, the notification log and the home map, which were not reloaded before.
- A screen whose browser stops reading entirely (for example a laptop that went to sleep) is still disconnected
  after 30 seconds without progress, and reconnects by itself when it wakes up.

**Nothing to do on upgrade.** The behaviour is on for everyone. Two new settings exist for unusual installations
(API only, `PUT /api/settings`; defaults suit most sites): `ws_queue_max_frames` (default 10 000, the fixed value of 1.8.1 — how many updates
may wait for one screen before it is told to catch up) and `ws_send_timeout_s` (default 30 — how long a screen
may stop reading before it is disconnected).

**Compatibility.** An older browser tab still open during the upgrade keeps working; it simply ignores the new
"catch up" message. After a very large outage such a tab can show some out-of-date states until it reconnects
or is reloaded (before, it was disconnected and reloaded the tree and dashboard), so reload open tabs after the
upgrade. Wall screens in kiosk mode are not affected.
