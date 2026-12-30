# WeAreBoss

A free WHM plugin that brings most of the daily work on a cPanel server into one place: security, speed, programs, sites, mail, errors, backups and alerts. It says in plain words what is wrong and what to do about it.

Created by [Rahul Verma](https://github.com/veerahulverma).

![The Dashboard with example data](docs/dashboard.png)

## Requirements

- cPanel/WHM and root access
- AlmaLinux, Rocky Linux, CloudLinux or RHEL, version 8 or 9

**So far it is tested only on AlmaLinux 8 with cPanel and Apache.** On the other systems, and with LiteSpeed in place of Apache, expect rough edges and try it on a test server first.

You do not need Cloudflare. The parts for it stay unused.

## Install

Run this as root on your server:

```
git clone https://github.com/veerahulverma/weareboss.git
cd weareboss
bash install.sh
```

If `git` is missing, install it with `dnf install git`.

Then open **WHM > Plugins > WeAreBoss**. Only root can open it.

**The first installation also installs the free programs that your server needs**, one after the other in the background: the [required programs](#required-programs) such as firewalld and ImunifyAV, and everything that the *Programs* page recommends for this server. You see the progress on the pages *Protection* and *Programs*. A program that breaks Apache or a site is taken out again. firewalld opens every port in use first, and is left out if another firewall runs.

To install only the plugin and choose the programs yourself:

```
bash install.sh --only-plugin
```

No protection, limit or schedule is turned on until you do it in the panel.

The Dashboard shows the first steps:

1. **Protection:** read [Before you turn these on](#before-you-turn-these-on), then press *Auto setup*.
2. **Speed:** compare the three profiles with your present settings.
3. **Settings:** turn on alerts by email or Telegram.

## How it treats your server

- **It shows before it changes.** Most buttons that can disturb sites or mail ask first and say what will happen.
- **It checks after it changes.** If a service does not accept a new setting, the earlier one comes back. Changes of speed, programs and PHP also open some of your sites before and after.
- **You can take most changes back.** *Settings > History* has an Undo button where that is possible. An undo stops if somebody changed the same setting since.
- **It uses cPanel's own settings and scripts** wherever cPanel has them.

It runs as root and no check finds everything. Have a backup, and make big changes at a quiet time.

### How to undo

| Changed on | How to take it back |
|---|---|
| Speed, Programs, Sites and SSL, WordPress, Malware, PHP, Private files, Services, Mail, Backups, Settings | *Settings > History > Undo* |
| Protection | The switch next to the setting |
| Firewall: Open ports | *Go back to the earlier list* on the same page |
| Firewall: WHM and cPanel sign-in, HTTPS redirect, Cloudflare | Change the choice on the same page. These are not in the history |

**These cannot be undone:** new passwords, restored WordPress backups, deleted mails, deleted backup copies, mail that was refused while an account was stopped, installed system updates and restarts. A removed cache comes back empty.

## Pages

The menu on the left has four groups. A page opens in place, without loading WHM again, and a switch works at once and shows its new state. Without JavaScript everything still works as normal links and buttons.

| Group | Page | What you do there |
|---|---|---|
| | **Dashboard** | See the state of the server and what needs attention |
| | **Problems** | Errors in one list, why a site is down, why the server is slow, a report for support |
| Websites | **Sites and SSL** | See which sites open, certificates, redirect port 80 to https |
| | **WordPress** | All WordPress sites: updates, plugins, backups, new sites |
| | **PHP** | PHP version and limits of each site, install versions and extensions |
| | **Speed** | Fit Apache, PHP and the database to the server |
| Security | **Protection** | Install security programs, turn on protections, close private files |
| | **Malware** | Scan accounts, see harmful files, ignore wrong findings |
| | **Firewall** | Choose open ports, and which domains open WHM and cPanel |
| | **Cloudflare** | Keep the Cloudflare address list current, watch tunnels |
| Server | **Programs** | Install and remove programs, install all updates, open the other plugins of WHM |
| | **Monitor** | Charts of the last day, week and month |
| | **Services** | Running services, the database, disk space |
| | **Mail** | Waiting mail, who sends how much, domain records, blocklists |
| | **Backups** | Who has a good backup, make one, test one, get a file back |
| WeAreBoss | **Settings** | Alerts, weekly report, history with Undo, updates |

A number next to a page in the menu shows how many things need attention there.

## Dashboard

- **State:** processor, memory, disk, number of sites and time since the last restart.
- **What to do now:** what the other pages found, urgent things first, each with a link to the right page. **Hide** takes an entry off the list, and it sends no alerts. Some entries come back when the problem grows.
- **Last 24 hours:** charts of the processor, memory and network, if the server records them (package `sysstat`), and the sites with the most errors. *Hour by hour* shows the same numbers as a table.
- **Details:** protections by category, certificates, PHP versions, the largest accounts, the last backup and mail. Some of these appear after their own page was opened once.
- **Services:** what runs and what does not.

The Dashboard changes nothing on the server.

## Problems

- **Errors:** Apache, PHP, database, mail, cPanel and PM2 in one list. Equal errors are one line, and common ones come with an explanation and a solution.
- **Site not working:** checks DNS, Cloudflare, certificate, Apache, PHP, disk and database one by one and names the likely cause.
- **Server slow:** which accounts, programs and database queries that use the most right now.
- **Support report:** a text for somebody who helps you. Passwords, tokens and email addresses are masked, but read it before you send it.

**Clear all errors** empties the error logs in this list, on the server and in the accounts. A packed copy is kept first in `/var/cpanel/weareboss/cleared-logs/`, for the last three times. The mail log is the record of all mail, and cPanel protects its own log, so these two are not emptied: their older errors are only left out of the list.

The other parts of this page only read, except for the restart buttons and the switch of the slow query log.

## Protection

![The Protection page with example data](docs/security.png)

The page reads the real state from the server, so settings you made by hand count too.

### Required programs

| Program | Needed for |
|---|---|
| firewalld | The Firewall page |
| ImunifyAV | The daily malware scan and the malware email |
| mod_remoteip (Apache) | Seeing the real visitor behind Cloudflare |
| cloudflared | Only if you want to open WHM through a Cloudflare Tunnel |

- **firewalld:** every port in use is opened before the firewall starts. If CSF or another firewall already runs, firewalld is not installed, and the Firewall page cannot be used.
- **ImunifyAV:** its installer runs only with a valid signature from CloudLinux.
- **cloudflared:** connect it afterwards with the command from your Cloudflare dashboard. The plugin never asks for the token.

### Settings

Each setting has a switch. **Auto setup** turns on everything that is still off. **Leave out** marks a setting you do not want, so nothing asks for it again.

| Category | Setting | What it does |
|---|---|---|
| Malware | Daily scan | Updates ImunifyAV and scans every account at the time you choose |
| | Email when malware is found | Sends you the list of files. It never changes or deletes them |
| Sign-in | No password reset by email | Removes the reset link from the cPanel sign-in page |
| | Root password does not open cPanel | A leaked root password does not open every account at once |
| | Strong passwords only | New passwords need a strength of 65 or more |
| Updates | cPanel and system updates | Installs new versions every night |
| | Kernel updates | Includes the kernel. The server is never restarted for you |
| Firewall | Real visitor addresses | Apache sees the visitor's address, not Cloudflare's |
| Database | Database for this server only | MySQL or MariaDB no longer answers other servers |
| Mail | Hourly email limit | Limits mails per domain and hour, 100 unless you choose another number |
| | Encrypted sign-in for mail apps | Passwords are no longer sent as plain text |
| | Refuse mail to unknown addresses | Mail to names that do not exist is refused, not collected |
| PHP and Apache | Hidden login cookies | Page scripts cannot read PHP login cookies |
| | No passwords in PHP errors | Error reports leave out the values a command was called with |
| | Hidden version numbers | Apache and PHP do not tell their exact version |
| | Accounts kept apart | Apache does not follow shortcut files into another account |

### Before you turn these on

- *Database for this server only* restarts the database once. It is refused while a database user may sign in from another server, or while another server is connected.
- *Encrypted sign-in for mail apps* stops mail apps that are set up without SSL, until SSL is turned on in the app.
- *Refuse mail to unknown addresses* ends catch-all delivery to the main mailbox of an account. Forwards to a real address stay.
- *Hourly email limit* can hold back newsletters. Choose a number that fits your customers.

Turning a switch off brings back the value from before, or the usual one if the setting was already on when the plugin first saw it. Turning off the email limit removes the limit altogether.

### Private files

Finds private files that visitors can open (such as `.env`, `.git` and database copies) in the main folder of each site. One Apache rule can close them, for one site or for all. It deletes nothing.

If a file was open, change the passwords in it. Somebody may have seen it already.

## Malware

Uses the free scanner ImunifyAV, which WeAreBoss installs. The daily scan runs only while its switch is on. You find the switch and the time of the scan here and on the *Protection* page. ImunifyAV ends by itself when it has nothing to do and wakes up when it is needed, so WeAreBoss does not report that as a problem.

- **Overview:** scan one account or all, see what runs and what waits, stop a scan. *Second opinion* reads one account with ClamAV too.
- **Harmful files:** look at the first lines of a file as text, scan it again, **lock it away**, or mark it as harmless.
- **Ignored files:** what the scanner skips. Take an entry off, or add one.

*Lock away* moves the file out of the site into a folder that only root can read. You can put it back from the same page. A site may need the file, so open the site afterwards. ImunifyAV does not clean files, that needs the paid Imunify360.

## Firewall

### Open ports

Write down the ports that everyone may reach. All others are closed to the outside.

- The page shows which running programs would lose their outside access.
- SSH always stays open.
- A new list is on trial for 5 minutes. **Without your confirmation the earlier ports come back**, also after a restart.
- A list that closes the WHM port 2087 while you use it is refused.
- Ports 80 and 443 can be limited to Cloudflare. Use this only if all your sites are behind Cloudflare, because all others close.

### WHM and cPanel sign-in

For each main domain, and separately for WHM (port 2087) and cPanel (port 2083), choose one:

| Choice | Main domain | Subdomains |
|---|---|---|
| Allow | Opens | Opens |
| Host only | Opens | Blocked |
| Block | Blocked | Blocked |

The server's own hostname always stays open. Websites are not affected.

**How it works:** the plugin reads the domain name at the start of each encrypted connection and rejects blocked names in the firewall. As soon as anything is blocked, connections that name no domain of this server are refused too. So **WHM no longer opens by IP address, only by name.**

**Behind Cloudflare**, some domains arrive without a name. Those are closed even when set to Allow. Use the server's own hostname, or set their SSL mode to Full in Cloudflare and test again.

## Sites and SSL

- **All sites:** opens or not, time to answer, certificate, PHP version and disk use. Check by hand or on a schedule. The server is asked directly, so problems in DNS or Cloudflare do not show here. Use *Problems > Site not working* for those.
- **Certificates:** days left, what is not covered, why AutoSSL failed for a site.
- **AutoSSL** (on the same tab): *Run for all accounts* or for one, the next run, the log of each run with its problems first, the emails it sends, and whether it may replace certificates from elsewhere.

### HTTPS redirect

Port 80 stays open but only sends visitors to https. You can leave out single domains, together with their subdomains. Certificate checks keep working.

Each newly added domain is tested through its public address when you save. If Cloudflare reaches it on port 80 (SSL mode Flexible), a redirect would loop, so the domain is left off. If you change a domain to Flexible later, turn its redirect off first.

## WordPress

Uses WP Toolkit, which comes with cPanel. Without it a button installs it.

- **All sites:** version, waiting updates, PHP, certificate and state of every WordPress site. Sites that WP Toolkit does not know yet can be searched and added.
- **One site:** turn plugins and themes on or off, automatic updates, visibility for search engines, maintenance mode, debug mode, backups, a new password for an administrator.
- **Updates:** one, some, or everything on all sites.
- **New site:** install WordPress in an empty folder of a domain.

**Before each update** the replaced folders and the database are copied to `.weareboss-wordpress` in the home folder of the account. The last three copies stay. If the site does not open afterwards, the earlier files come back, and the database only if the files alone do not help. What visitors wrote to the site in those minutes is then lost. An Undo later brings back the files only.

## PHP

- **PHP of each site:** change the version or the limits of many sites at once. A site that worked before and fails after gets its earlier setting back. Pages behind a sign-in are not tested.
- **Versions and extensions:** install a version with the same extensions as one you have, see which versions no longer get security fixes, and add or remove an extension with its switch. No site changes its version by this.

## Speed

Three profiles, calculated from the memory, processor, disk, number of sites and database size of your server and the memory its programs really use:

| Profile | For whom | How it divides the server |
|---|---|---|
| **Fast** | A few people who use their sites a lot | Much for each site |
| **Balanced** | A normal mix | Good speed for all, one busy site does not slow the others |
| **Busy** | Very many visitors at the same time | Many small places, each given back quickly |

- **Compare** shows every value now and new, why it changes, and how the memory is divided.
- **Own numbers:** set each value yourself. Values outside the safe range are refused.
- **One site:** give a single site its own PHP limit. Apache and the database are shared by all sites.
- **Cache per account:** gives one account its own Valkey or Redis, which other accounts cannot read. You then connect the site to it yourself.
- **Speed test:** measures up to 10 sites from inside the server, so you can compare before and after.

It changes the limits of Apache, PHP-FPM, the PHP code cache and the database. The database restarts if its cache size changes, and sites then show an error for a short time.

After a change the server is watched for 10 minutes. If something stops working, the earlier settings come back. **Without an answer the new settings are kept.**

> Settings that were tuned by hand can be better than a formula. Compare first.

## Programs

Each program has a sentence on what it does and whether **your** server needs it. Install all recommended, tick some, or take one.

| Group | Examples |
|---|---|
| Speed | Valkey or Redis, Memcached, HTTP/2, Brotli, NGINX |
| Security | ImunifyAV, ClamAV, firewalld, mod_remoteip |
| Websites | WP Toolkit, PHP, Node.js, Composer, ImageMagick |
| Tools | git, htop, ncdu, iotop, tmux |
| Cloudflare | cloudflared |
| Paid | LiteSpeed, JetBackup, Imunify360, KernelCare, Softaculous (information and links only) |

- If Apache or a site fails after a part of the web server was installed, that part is taken out again.
- **NGINX** takes over ports 80 and 443. Sites can be unreachable for up to a minute.
- **Uninstall** first shows who uses the program, and refuses when other packages would go with it. Some programs, such as firewalld, are not removed here, and the page says why.

- **Updates of the system:** shows which new versions wait and installs all of them. The sites are checked before and after.

### WHM plugins

Lists every other plugin of your WHM and opens it inside the panel. A plugin that you install later appears by itself. WP Toolkit, ImunifyAV, ClamAV and Munin have their own pages here, called WordPress, Malware and Monitor.

## Monitor

Charts of the processor, load, memory, disk and network for 24 hours, 7 days and 30 days, and how much each account used today. The numbers come from the package `sysstat`, which records them every 10 minutes and usually keeps them for 28 days.

## Services

- **Services:** state and restart. Where a service can test its settings, that happens before the restart.
- **Database:** slow queries, big tables, tables without a primary key.
- **Disk space:** what fills the disk, and recently changed code files of an account.

It changes only two things: it restarts a service after a question, and it turns the slow query log of the database on or off.

## Mail

- **Waiting mail:** grouped by sender and reason. Try again or delete.
- **Who sends:** mails of each account, unusual rises, a limit for one account. *Hold* keeps its outgoing mail on the server, *Stop* refuses it, and refused mail is lost.
- **Domain records:** checks SPF, DKIM, DMARC and MX and shows the exact record to add. If this server hosts the DNS, it can add the record for you. **Fix all** corrects SPF and DKIM of every such domain at once, and leaves domains alone that say on purpose that they send no mail.
- **Blocklists:** whether the server's address is listed, and where to ask for removal.

Subjects and content of mails are never shown, and addresses are masked.

## Backups

Works with cPanel's own backups. It does not replace a second backup in another place.

- Last runs, free space, where the copies are, and a warning if all copies are on the same server.
- **Backup settings:** if backups are off or keep too few copies, it offers settings that fit your disk.
- Each account with its last good backup. Missing or unusually small ones come first.
- **Back up all accounts now** starts cPanel's own backup with the settings of the schedule.
- **Back up now** for one account, and **Test** to make sure a copy can be read to its end.
- **Get one file or database back:** it is placed in a new folder of the account. Live files are never overwritten and nothing is imported.

It never changes or deletes a copy that cPanel made. Copies made with *Back up now* stay until you delete them. To restore a folder or a whole account, the page links to WHM's own tools.

## Cloudflare

- **Address list:** once a day the official Cloudflare list is read, and the firewall and Apache are updated. A list that looks wrong is not used. It needs the firewall list that is made when you limit ports 80 and 443 to Cloudflare under *Firewall > Open ports*, and that choice turns the daily update on.
- **Tunnels:** every 10 minutes each `cloudflared` service, and each `cloudflared` in a saved PM2 list, is checked. One that is down is started. If it does not come back, the WHM contact address gets an email, at most once an hour.

## Settings

- **Alerts** by email and Telegram: choose the kinds, how often to check and quiet hours. The same problem is sent at most once a day, and you can hear when it is solved. If the whole server is down, it cannot send anything.
- **Weekly report** by email or Telegram.
- **History:** the last 300 changes, with Undo.

The Telegram token is kept in a file only root can read. The page shows no more than its last four characters.

## Update and go back

Open *Settings > About and updates*. If GitHub has a higher version number, the page shows the list of changes and an **Update** button. Nothing is installed until you press it, and your choices stay.

After an update, **Go back to the earlier version** on the same page brings back the version before. Neither runs while a change is still working or a speed change is on trial.

## Remove

Run this in the folder you installed from:

```
bash uninstall.sh
```

- **It stops:** the rules for WHM and cPanel, the https redirect, alerts, the daily malware scan and its email, and all other scheduled jobs. A change of ports or speed that is still on trial is taken back.
- **It leaves:** the other settings, closed ports, installed programs and backups.
- **It deletes:** the plugin and `/var/cpanel/weareboss`, with the history and the values from before. Files that you locked away move to `/var/cpanel/weareboss-quarantine` first.

So undo what you do not want **before** you remove the plugin. If ports 80 and 443 are open to Cloudflare only, open them to everyone first, because the address list is no longer updated afterwards.

## Privacy

The plugin sends no data about your server to its author. It connects only to:

| Address | Why |
|---|---|
| GitHub | Look for updates when you open *About and updates* |
| Cloudflare | Address list, cloudflared |
| CloudLinux | ImunifyAV and its updates |
| cPanel, WP Toolkit and your package sources | Programs you install |
| wordpress.org | Newest WordPress version, when you look for private files |
| DNS servers (also Cloudflare's public one) and mail blocklists | Checks on the Mail and Problems pages |
| Telegram | Only if you connect a bot |
| Your own domains | Redirect test and site checks |

## Files on your server

| Path | Content |
|---|---|
| `/usr/local/cpanel/whostmgr/docroot/cgi/weareboss/` | The plugin |
| `/var/cpanel/weareboss/` | Your choices, the values from before, results of checks |
| `/etc/cron.d/weareboss*` | Scheduled jobs, only while they are on |
| `/etc/apache2/conf.d/weareboss-*.conf` | Apache rules, only while they are on |
| `/var/log/weareboss.log`, `/var/log/weareboss-scan.log` | What was changed, and the daily scan |
| `weareboss` in the cPanel backup folder | Copies made with *Back up now* |

Settings of cPanel, Apache, PHP, the database and mail are written to their usual places.

## For developers

- [docs/pages.md](docs/pages.md) explains how a page is built and the rules it follows.
- Raise the number in `plugin/VERSION` and push to `main`. Without a higher number no update is offered.
- Updates run as root on every server that installs them, so protect the GitHub account with two-step login.
