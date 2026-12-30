"""WeAreBoss: reads the error logs of this server for the Problems and Services pages and explains common errors in plain words.
Attack messages of ModSecurity are left out. Files below /home belong to customers: no link is followed at the end,
and a file has to belong to the account itself, so a linked folder cannot show somebody else's file."""

import os, re, pwd, glob, gzip, time, shutil, calendar, itertools, subprocess
import core

APACHE = '/etc/apache2/logs/error_log'
CPANEL = '/usr/local/cpanel/logs/error_log'
EXIM = '/var/log/exim_'
EA = '/opt/cpanel'
HTTPD = '/etc/apache2/conf/httpd.conf'
SOURCES = [
    ('apache', 'Apache'),
    ('php', 'PHP in a site'),
    ('fpm', 'PHP-FPM'),
    ('db', 'Database'),
    ('mail', 'Mail'),
    ('cpanel', 'cPanel'),
    ('pm2', 'PM2 programs'),
]
WEEK = 7 * 86400
CLEARED = core.DIR + '/errors-cleared.json'
COPIES = core.DIR + '/cleared-logs'

E = 'WHM > EasyApache 4'
INI = 'WHM > MultiPHP INI Editor'
KNOWN = [
    (i.rstrip('*'), i.endswith('*'), level, re.compile(p, re.I), title, why, do)
    for i, level, p, title, why, do in [
        # disk, quota, memory: they cause many other errors, so they come first
        (
            'space',
            'bad',
            r'no space left on device|ENOSPC|errno: 28|disk is full',
            'The disk is full',
            'A program could not write because the disk or its file table is full.',
            'Open the Disk tab, find what fills the disk and free some space. Then check the database and mail.',
        ),
        (
            'quota',
            'bad',
            r'disk quota exceeded|EDQUOT|errno: 122',
            'The account has used all its disk space',
            'The quota of the account is full, so the site cannot save files, sessions or mail.',
            'Raise the quota in WHM > Modify an Account, or delete old backups and logs in the account.',
        ),
        (
            'mem',
            'bad',
            r'allowed memory size of \d+ bytes exhausted|out of memory \(allocated',
            'PHP ran out of memory',
            (
                'One page needed more memory than the PHP limit allows. A heavy plugin or a big image or export often'
                ' causes it.'
            ),
            'If one page or plugin causes it, look at that first. Otherwise raise memory_limit for this site in '
            + INI
            + '.',
        ),
        (
            'heap',
            'bad',
            r'javascript heap out of memory',
            'A Node.js program ran out of memory',
            'The program needed more memory than Node.js gives it. It may never free what it used.',
            'Ask the developer to look for a memory leak. A higher --max-old-space-size only gives more time.',
        ),
        (
            'oom',
            'bad',
            r'cannot allocate memory|out of memory|ENOMEM',
            'The server or the account ran out of memory',
            'A program asked for memory and got none.',
            'Look at Problems > Server slow to see who uses the memory. Lower the number of PHP processes, or add RAM.',
        ),
        # PHP
        (
            'time',
            'bad',
            r'maximum execution time of \d+',
            'A PHP page took too long and was stopped',
            (
                'The page did not finish within the time limit. It often waits for another server or a slow database'
                ' query.'
            ),
            (
                'Look at the file named in the example. See the Database tab for slow queries. Raise max_execution_time'
                ' only for work that really needs it.'
            ),
        ),
        (
            'extf',
            'bad',
            (
                r'call to undefined function'
                r' \\?(mysqli?_|curl_|image|mb_|simplexml_|iconv|gz|intl|bc[a-z]+\(|json_|ctype_|zip_|exif_|ftp_|imap_|ldap_|xml_|utf8_|pg_|sodium_|openssl_|finfo_|gmp_|token_|posix_|sqlite)'
            ),
            'A PHP extension is missing',
            (
                'The site uses a function of a PHP extension that is not installed for its PHP version. Functions that'
                ' start with mysql_ no longer exist since PHP 7.'
            ),
            'Install the extension for this PHP version in ' + E + '. For mysql_ functions the site has to be updated.',
        ),
        (
            'extc',
            'bad',
            (
                r'class'
                r' ["\']?\\?(ziparchive|imagick|mysqli|pdo|soapclient|redis|memcached?|intl\w+|numberformatter|collator|domdocument|xmlreader|xmlwriter|simplexmlelement|sqlite3|xsltprocessor|finfo)["\']?'
                r' not found|could not find driver'
            ),
            'A PHP extension is missing',
            'The site needs a PHP extension that is not installed for its PHP version.',
            'Install the extension for this PHP version in ' + E + '.',
        ),
        (
            'disabledf',
            'bad',
            (
                r'has been disabled for security reasons|call to undefined function'
                r' \\?(exec|shell_exec|system|passthru|popen|proc_open|putenv|set_time_limit)\b'
            ),
            'The site uses a PHP function that is turned off',
            'The function is listed in disable_functions. That is often done on purpose for safety.',
            (
                'Prefer a plugin or setting that does not need it. Allow it only for this site and only if you trust'
                ' its code.'
            ),
        ),
        (
            'undeff',
            'bad',
            r'call to undefined (function|method)',
            'PHP code calls something that does not exist',
            'A file of the site, a plugin or a theme is missing, only half updated, or made for another PHP version.',
            (
                'Update or reinstall the plugin named in the path. If it began after a PHP change, go back to the'
                ' earlier version.'
            ),
        ),
        (
            'class',
            'bad',
            r'(class|interface|trait) ["\']?[\w\\]+["\']? not found',
            'A PHP class was not found',
            'A file is missing, an update stopped half-way, or composer packages were not installed.',
            'Reinstall the plugin or theme named in the path, or run composer install as the account.',
        ),
        (
            'parse',
            'bad',
            r'parse error|syntax error, unexpected',
            'A PHP file has a typing mistake or needs a newer PHP',
            (
                'PHP cannot read the file, so the page stays empty. Often the file was edited by hand or uses newer PHP'
                ' words.'
            ),
            (
                'Undo the last edit of the file in the example. If nobody edited it, choose a newer PHP version for the'
                ' site.'
            ),
        ),
        (
            'ioncube',
            'bad',
            r'ioncube|sourceguardian',
            'The site needs a loader for protected PHP files',
            'Some paid scripts are encoded and need the ionCube or SourceGuardian loader.',
            'Install the loader for this PHP version in ' + E + '.',
        ),
        (
            'include',
            'bad',
            r'failed opening required|require(_once)?\(.*failed',
            'A PHP file that the site needs is missing',
            (
                'The code loads a file that is not there. It was deleted, renamed, quarantined by a scanner or never'
                ' uploaded.'
            ),
            'Restore the file from a backup or reinstall the plugin. Check ImunifyAV if the file vanished on its own.',
        ),
        (
            'optional',
            'warn',
            r'include(_once)?\(.*failed',
            'A PHP file is missing, but the page goes on',
            'The code includes a file that is not there. A part of the page can be missing.',
            'Restore the file, or correct the path in the file that is named in the example.',
        ),
        (
            'basedir',
            'bad',
            r'open_basedir restriction',
            'PHP may not open this folder',
            'open_basedir keeps each site inside its own folder, and the code tried to leave it.',
            'Correct the path in the settings of the site. The protection should stay on.',
        ),
        (
            'dynlib',
            'bad',
            r'unable to load dynamic library',
            'A PHP extension could not be loaded',
            'The PHP settings name an extension whose file is missing or belongs to another PHP version.',
            'Reinstall the extension in ' + E + ', or remove its line from the php.ini of the site.',
        ),
        (
            'perm',
            'warn',
            (
                r'failed to open stream: permission'
                r' denied|(mkdir|unlink|rename|file_put_contents|fopen|copy|move_uploaded_file|touch|chmod)\(.*permission'
                r' denied|EACCES|operation not permitted'
            ),
            'A file or folder may not be opened or written',
            (
                'It belongs to another user or has too strict permissions. This often follows a copy or restore done as'
                ' root.'
            ),
            (
                'Folders are normally 755 and files 644, and they belong to the account. Correct only the path in the'
                ' example.'
            ),
        ),
        (
            'nofile',
            'warn',
            r'failed to open stream: no such file|no such file or directory in ',
            'The site tried to open a file that is not there',
            'A cache, upload or language file is missing.',
            'Often harmless once. If it repeats, clear the cache of the site or correct the path.',
        ),
        (
            'redeclare',
            'bad',
            r'cannot (re)?declare',
            'The same PHP function or class is loaded twice',
            'Two plugins, or two copies of one plugin, bring the same code.',
            'Turn off the plugin that was added last, or delete the second copy.',
        ),
        (
            'types',
            'bad',
            (
                r'uncaught (typeerror|valueerror|argumentcounterror|error: unsupported'
                r' operand|divisionbyzeroerror)|division by zero|unsupported operand types'
            ),
            'PHP code got a value it cannot work with',
            'Older code often breaks this way after a change to PHP 8.',
            'Update the plugin or theme named in the path, or choose the earlier PHP version until an update exists.',
        ),
        (
            'nesting',
            'bad',
            r'maximum function nesting level|maximum call stack',
            'PHP code calls itself without end',
            'A fault in the code or two plugins that call each other.',
            'Turn off the plugin that was added last. The path in the example shows where it happens.',
        ),
        (
            'headers',
            'warn',
            r'headers already sent',
            'Text was sent before the page headers',
            'A blank line or a message before the opening PHP tag, so cookies and redirects fail.',
            'Remove blank lines at the start or end of the file that is named after "output started at".',
        ),
        (
            'post',
            'warn',
            r'POST Content-Length of|exceeds the limit of \d+ bytes|upload_max_filesize',
            'An upload was larger than PHP allows',
            'The visitor sent more than post_max_size or upload_max_filesize allows.',
            'Raise both values for this site in ' + INI + ' if such uploads are wanted.',
        ),
        (
            'vars',
            'warn',
            r'input variables exceeded',
            'A form had more fields than PHP allows',
            'Big menus or product forms lose part of what was typed.',
            'Raise max_input_vars for this site in ' + INI + ', for example to 5000.',
        ),
        (
            'session',
            'warn',
            r'session_start\(\).*(failed|denied)|failed to (read|write) session',
            'PHP could not save a session',
            'Visitors are signed out or cannot sign in. The session folder is full, missing or may not be written.',
            'Check free disk space and the session.save_path of this site in ' + INI + '.',
        ),
        (
            'urlfopen',
            'warn',
            r'allow_url_fopen',
            'The site may not open web addresses as files',
            'allow_url_fopen is off, which is safer.',
            'Ask the developer to use curl instead. Turn the setting on only if there is no other way.',
        ),
        (
            'dnsout',
            'warn',
            (
                r'getaddrinfo.*failed|could not resolve host|EAI_AGAIN|ENOTFOUND|name or service not known|temporary'
                r' failure in name resolution'
            ),
            'A name could not be looked up',
            'The site or program wanted to reach another server, but its name gave no address.',
            (
                'Check the address for a typing mistake. If many sites have this, the DNS resolver of the server has a'
                ' problem.'
            ),
        ),
        (
            'sslout',
            'warn',
            r'SSL operation failed|certificate verify failed|SSL certificate problem|unable to get local issuer',
            'A connection to another server had a certificate problem',
            'The certificate of the other side is expired or not trusted, or the site has an old list of authorities.',
            'Check the certificate of the other server. Do not turn the check off in the code.',
        ),
        (
            'mailfn',
            'warn',
            r'\bmail\(\)|could not instantiate mail function',
            'The site could not send an email',
            'The mail program refused the message, often because of a wrong sender or a sending limit.',
            'Look at the Mail page. A site sends more reliably with SMTP and a real mailbox.',
        ),
        # database, seen by a site or by the server itself
        (
            'dbconns',
            'bad',
            r'too many connections|max_user_connections|max_connections_per',
            'Too many database connections at once',
            'All connections are in use, so sites show a database error. Slow queries often hold them.',
            (
                'See running queries in Problems > Server slow and slow queries in the Database tab before raising'
                ' max_connections.'
            ),
        ),
        (
            'dbgone',
            'bad',
            r'server has gone away|lost connection to (mysql|server)|error while sending QUERY packet',
            'The database closed the connection',
            'The database restarted, the query was too large, or the site waited too long between two queries.',
            (
                'If it happens at the same time for many sites, the database restarted: look at its errors. If it is'
                ' one site, raise max_allowed_packet or shorten the work.'
            ),
        ),
        (
            'dbsock',
            'bad',
            r'\(2002\)|can\'t connect to (local )?(mysql|server)|\[2002\]',
            'The site could not reach the database',
            'The database was not running, or the site has a wrong server name.',
            (
                'Check the database on the Services page. In the settings of the site the server name is normally'
                ' localhost.'
            ),
        ),
        (
            'dbdenied',
            'warn',
            r'access denied for user',
            'Wrong database user or password',
            (
                'A site or program signs in with a user, password or database that does not match. A line about'
                ' Cpanel::MysqlUtils comes from cPanel itself and is harmless.'
            ),
            (
                'Set a new password for the user in cPanel > MySQL Databases and put the same one into the settings of'
                ' the site.'
            ),
        ),
        (
            'dbcrash',
            'bad',
            r'marked as crashed|table .* is crashed|incorrect key file for table',
            'A database table is damaged',
            'A table of the older MyISAM kind was not closed properly, often after a full disk or a hard stop.',
            'Repair it in WHM > Repair a MySQL Database. Make a backup of the database first.',
        ),
        (
            'innodb',
            'bad',
            r'innodb.*(corrupt|unable to|cannot|error|assertion|fail)|page \[.*log sequence number',
            'The database reports a storage problem',
            'InnoDB, the main storage of the database, could not read or write something.',
            'Make a backup of all databases now, check the disk, and ask an expert before a restart.',
        ),
        (
            'dbtable',
            'bad',
            r'(table|view) .* doesn\'t exist|base table or view not found',
            'A database table is missing',
            'The import was not complete, the table prefix is wrong, or a plugin did not create its tables.',
            'Check the table prefix in the settings of the site, or import the missing table from a backup.',
        ),
        (
            'dbname',
            'bad',
            r'unknown database|no database selected',
            'The database of the site does not exist',
            'The name in the settings of the site is wrong, or the database was deleted.',
            'Compare the name with cPanel > MySQL Databases.',
        ),
        (
            'dbcol',
            'warn',
            r'unknown column',
            'A database column is missing',
            'The code is newer than the database. An update did not finish.',
            'Open the admin page of the site and let it update its database, or run the update again.',
        ),
        (
            'dblock',
            'warn',
            r'lock wait timeout|deadlock found',
            'Two database changes blocked each other',
            'Several visitors or jobs changed the same rows at the same time.',
            'Harmless once. If it repeats, look for a long import or a job that runs too often.',
        ),
        (
            'dbdup',
            'warn',
            r'duplicate entry',
            'A database entry exists already',
            'The code tried to add the same entry twice.',
            'Usually harmless. If a table can no longer add rows, its counter may be damaged.',
        ),
        (
            'dbsql',
            'warn',
            r'error in your SQL syntax',
            'A database query is written wrongly',
            'A fault in a plugin, or somebody typed strange text into a form.',
            (
                'Update the plugin. If it comes from a form, the developer should use prepared statements, because this'
                ' can be a security hole.'
            ),
        ),
        (
            'dbabort*',
            'grey',
            r'aborted connection',
            'A site ended without closing its database connection',
            'A page was stopped or ran out of time.',
            'Harmless in small numbers.',
        ),
        (
            'dbfiles',
            'bad',
            r'too many open files|EMFILE|errno: 24\b',
            'A program may not open more files',
            'The limit for open files is reached.',
            (
                'For the database, WHM > Edit SQL Configuration has open_files_limit. For a program, look for files or'
                ' connections it never closes.'
            ),
        ),
        (
            'wpdb',
            'warn',
            r'wordpress database error',
            'WordPress reports a failed database query',
            'A plugin sent a query that the database refused.',
            'Update the plugin that is named at the end of the example.',
        ),
        # notices: last among the PHP lines
        (
            'undefv',
            'grey',
            (
                r'undefined (variable|index|offset|array key|property)|trying to (access array offset|get'
                r' property)|attempt to read property'
            ),
            'PHP code uses a value that is not set',
            'The page usually still works. It is a small fault in the code of the site.',
            'Tell the developer, or ignore it if the page works.',
        ),
        (
            'depr',
            'grey',
            r'\bdeprecated\b',
            'PHP code uses an old way of writing',
            'It works now but will stop working in a later PHP version.',
            'Update the plugin or theme before the next PHP change.',
        ),
        # Apache
        (
            'workers*',
            'bad',
            r'AH00161|AH00484|AH03490|MaxRequestWorkers|scoreboard is full',
            'Apache has no free place for more visitors',
            'All Apache workers were busy, so new visitors had to wait. Slow pages or an attack fill them.',
            (
                'See which site is busy in Problems > Server slow. The Speed page sets the number of workers for this'
                ' server.'
            ),
        ),
        (
            'fpmdown',
            'bad',
            (
                r'AH02454|AH01067|failed to (connect to|make connection to backend).*(fcgi|php-fpm|\.sock)|unix domain'
                r' socket .* failed|AH01079'
            ),
            'Apache could not reach PHP',
            'The PHP-FPM service of this version was stopped or restarted, or all its processes were busy.',
            'Check PHP-FPM on the Services page. If it runs, the site may need more PHP processes on the Speed page.',
        ),
        (
            'upstream*',
            'bad',
            (
                r'^(?!.*reading input brigade).*?(AH01075|AH01102|AH01110|timeout specified has expired|error reading'
                r' (response|from remote)|upstream timed out|premature.* closed connection)'
            ),
            'PHP or a program behind Apache did not answer in time',
            (
                'The page needed longer than Apache waits, or the process stopped while it worked. Visitors see error'
                ' 502, 503 or 504.'
            ),
            'Look for a slow query or a call to another server in this site. Problems > Site not working checks it.',
        ),
        (
            'proxy*',
            'bad',
            r'AH00957|AH00959|AH01114|AH00898|AH00940|attempt to connect to .* failed|connection refused.*proxy',
            'The program behind this site is not running',
            'Apache passes visitors to a program, for example Node.js, and nothing answered at its address.',
            'Look at PM2 on the Services page and start the program again.',
        ),
        (
            'body*',
            'grey',
            r'AH010(84|86|95|97)|request body|reading input brigade',
            'A visitor left before an upload was finished',
            'The connection ended while the visitor was still sending data to a page.',
            'Nothing to do if it is only now and then. If uploads often fail, check the upload limits of this site.',
        ),
        (
            'splitlogs*',
            'warn',
            r'AH00646|AH00106|splitlogs',
            'Apache lost its log writer for a moment',
            (
                'The cPanel program that sorts the access logs ended while Apache wrote to it. This happens around a'
                ' restart.'
            ),
            'Nothing to do if it happens only at restarts. If it goes on, restart Apache on the Services page.',
        ),
        (
            'htaccess',
            'bad',
            r'\.htaccess: |invalid command|not allowed here|\.htaccess.*(syntax|pcfg)',
            'A line in .htaccess is not accepted',
            (
                'Apache answers with error 500 for the whole folder. The line has a mistake or needs a module that is'
                ' missing.'
            ),
            'Remove or correct the line in the example. Lines that start with php_value do not work with PHP-FPM, use '
            + INI
            + ' instead.',
        ),
        (
            'loop',
            'bad',
            r'AH00124|exceeded the limit of 10 internal redirects',
            'The rules in .htaccess go round in circles',
            'A rewrite rule sends the visitor back to itself, which ends with error 500.',
            'Put the standard .htaccess of WordPress or your program back, then add your own rules one by one.',
        ),
        (
            'segv',
            'bad',
            r'exit signal (segmentation|abort|bus|illegal)|exited on signal (11|6|7)\b',
            'A process crashed',
            'PHP or Apache stopped in the middle of a page. A PHP extension or its cache is a common cause.',
            'Update the packages in ' + E + '. If it repeats, turn off the extension that was added last.',
        ),
        (
            'sslname',
            'warn',
            r'AH01909|AH01906|AH01916',
            'A certificate does not fit its site name',
            'Apache started with a certificate that has another name on it.',
            'Run WHM > Manage AutoSSL for the account.',
        ),
        (
            'sslbad',
            'bad',
            r'AH0256\d|AH02238|AH02240|AH02577|key values mismatch|AH01903',
            'A certificate cannot be used',
            'The certificate and its key do not belong together, or the file is damaged.',
            'Install the certificate again in WHM > Manage SSL Hosts.',
        ),
        (
            'stapling*',
            'grey',
            r'AH01941|AH01980|stapling',
            'The certificate authority did not answer a status question',
            'Apache asks the authority whether a certificate is still good. The site works without that answer.',
            'Nothing to do.',
        ),
        (
            'sslhand*',
            'grey',
            r'AH02008|AH01998|AH02003|SSL (library error|handshake)',
            'A visitor could not agree on an encrypted connection',
            'Very old browsers and robots often fail here.',
            'Nothing to do if it is only now and then.',
        ),
        (
            'pathperm',
            'bad',
            r'AH00035|AH00529|AH00132|search permissions are missing|file permissions deny server access',
            'Apache may not read a file or folder of the site',
            'The permissions are too strict, so visitors see error 403.',
            'The home folder is normally 711, public_html 750 with the group nobody, folders 755 and files 644.',
        ),
        (
            'noindex*',
            'grey',
            r'AH01276|directory index forbidden|no matching DirectoryIndex',
            'A folder has no start page',
            'There is no index.php or index.html, and Apache does not list folders. Visitors see error 403.',
            'Right for folders such as uploads. For the main folder of a site, upload an index file.',
        ),
        (
            'denied*',
            'grey',
            r'AH01630|AH01797|AH01620|AH01623|client denied by server configuration',
            'Apache refused a request because of a rule',
            (
                'A rule in .htaccess or in the server settings blocks this address or file. Mostly robots that look for'
                ' weak spots.'
            ),
            'Nothing to do, unless a real visitor is blocked.',
        ),
        (
            'auth*',
            'grey',
            r'AH01617|AH01618|password mismatch|user .* not found',
            'Somebody typed a wrong password for a protected folder',
            'The folder has its own password in Apache.',
            'Nothing to do if it is rare.',
        ),
        (
            'notfound*',
            'grey',
            (
                r'AH00128|AH01071.*primary script unknown|primary script unknown|script .* not found or unable to'
                r' stat|file does not exist|AH00127|AH02811|AH01264'
            ),
            'A page or script was asked for that does not exist',
            'Robots ask for many files that never existed. That is normal.',
            'Nothing to do, unless the site itself links to the file.',
        ),
        (
            'badreq*',
            'grey',
            r'AH0012[56]|AH00566|AH0056\d|AH10244|AH02429|invalid (uri|host|method)|request header',
            'Apache refused a broken request',
            'Almost always a robot.',
            'Nothing to do.',
        ),
        (
            'cgihead',
            'bad',
            r'premature end of script headers|AH01215|end of script output before headers',
            'A script stopped before it answered',
            'A CGI or Perl script has a fault or wrong permissions. Visitors see error 500.',
            (
                'The script needs the permission 755 and has to belong to the account. Other lines of the same time'
                ' show the reason.'
            ),
        ),
        (
            'suexec',
            'bad',
            r'suexec|AH01261',
            'A script was refused because of its owner or permissions',
            'Scripts and their folders may only be writable by the account itself.',
            'Set folders to 755 and scripts to 755, owned by the account.',
        ),
        (
            'handler',
            'bad',
            r'AH01144|no protocol handler was valid',
            'Apache misses a module for this site',
            'A rule passes visitors on, but the module for it is not installed.',
            'Install the proxy module that is named in the example in ' + E + '.',
        ),
        # PHP-FPM
        (
            'children',
            'bad',
            r'(max_children|pm\.max_children).*(consider|reached)|server reached (pm\.)?max_children',
            'A site needs more PHP processes than it may have',
            'All PHP processes of this site were busy, so visitors had to wait. Slow pages use them up quickly.',
            (
                'First look for slow pages and queries. If memory is free, raise the number for this site on the Speed'
                ' page.'
            ),
        ),
        (
            'fpmbusy',
            'warn',
            r'seems busy',
            'PHP-FPM had to start many processes at once',
            'More visitors came than the waiting processes could serve.',
            'Harmless for a short time. The Speed page can keep more processes ready.',
        ),
        (
            'fpmterm',
            'bad',
            r'execution timed out|terminating|executing too slow',
            'PHP-FPM stopped a page that took too long',
            'The page ran longer than the limit of PHP-FPM.',
            'Look for a slow query or a call to another server on this page.',
        ),
        (
            'fpmcurl',
            'grey',
            r'said into stderr: "?\s*(curl:|% Total|Dload|\d+ +\d+ +\d+)',
            'A site calls the curl program and its messages land here',
            'Not an error of the server. The code starts curl without the silent option.',
            'The developer can add -sS to the curl command.',
        ),
        (
            'fpmkill',
            'warn',
            r'exited on signal (9|15)\b',
            'A PHP process was stopped from outside',
            'The system ended it, for example because memory ran out or PHP was restarted.',
            'If it repeats, look at the memory in Problems > Server slow.',
        ),
        # Mail
        (
            'mxblock',
            'bad',
            r'spamhaus|barracuda|spamcop|sorbs|blocked using|blacklist|blocklist|poor reputation|listed (at|in|by)',
            'Another mail server blocks this server',
            'The address of this server is on a list of spam senders. Often one hacked site or mailbox sent spam.',
            (
                'Find the sender on the Mail page and stop it. Then ask the list named in the example to remove the'
                ' address.'
            ),
        ),
        (
            'spf',
            'warn',
            r'\b(SPF|DKIM|DMARC)\b|unauthenticated (email|mail)|5\.7\.(26|1).*authenticat|not authorized to send',
            'A message was refused because its sender could not be proven',
            'SPF, DKIM or DMARC of the domain is missing or wrong.',
            'Repair the records in WHM > Email Deliverability or on the Mail page.',
        ),
        (
            'ptr',
            'warn',
            r'reverse (dns|hostname)|\bPTR\b|rdns',
            'Another mail server misses the name of this server',
            'The reverse DNS name of this address is missing or does not fit.',
            'Set the reverse DNS at your hosting provider to the hostname of this server.',
        ),
        (
            'grey',
            'grey',
            r'gr[ea]y-?list|try again later|temporarily deferred|temporarily rejected',
            'Another mail server asked to try again later',
            'Many servers let a new sender wait. The mail is sent again on its own.',
            'Nothing to do if it goes away.',
        ),
        (
            'mlimit',
            'warn',
            (
                r'exceeded the max (emails|defers)|max defers and failures|too many'
                r' (messages|emails|connections|recipients)|rate limit'
            ),
            'A sending limit was reached',
            'A domain sent, or failed to send, more mail than allowed in an hour.',
            'Look on the Mail page who sends. A hacked form is a common cause.',
        ),
        (
            'mfull',
            'warn',
            r'mailbox (is )?full|over ?quota|quota exceeded|out of storage|mailbox size limit',
            'The mailbox of the receiver is full',
            'The message could not be stored.',
            'If it is a mailbox on this server, raise its size or delete mail.',
        ),
        (
            'muser*',
            'grey',
            (
                r'user unknown|no such user|unknown user|does not exist|address rejected|recipient rejected|mailbox'
                r' unavailable|unrouteable address|no such recipient'
            ),
            'The receiver does not exist',
            'A typing mistake or an old address in a list.',
            'Remove the address from forms and lists. Many of them harm the reputation of the server.',
        ),
        (
            'mconn',
            'warn',
            (
                r'connection (timed out|refused|reset)|retry timeout exceeded|host or domain name not found|lookup (did'
                r' not complete|failed)|network is unreachable|all hosts .* failing'
            ),
            'Another mail server could not be reached',
            'The other server is down, or its DNS is wrong.',
            'If many different servers fail, check whether your provider blocks outgoing mail. Otherwise wait.',
        ),
        (
            'mtls',
            'warn',
            r'TLS (error|session|required)|STARTTLS|ssl23|certificate (has )?expired',
            'A mail connection had an encryption problem',
            'The two servers could not agree on encryption.',
            'Check the certificate in WHM > Manage Service SSL Certificates if it concerns your own server.',
        ),
        # cPanel
        (
            'dcv*',
            'warn',
            r'autossl|\bDCV\b|acme-challenge|local http dcv',
            'A free certificate could not be checked',
            (
                'The authority wants to see a small file on the domain and got something else. A redirect, Cloudflare'
                ' or a wrong DNS address causes it.'
            ),
            'Let the address /.well-known/ of the domain through without a redirect, then run AutoSSL again.',
        ),
        (
            'proxytrust*',
            'grey',
            r'proxy trust miss',
            'cPanel did not believe the visitor address of a proxy',
            'WHM or cPanel was opened through a proxy that is not on its list.',
            'Nothing to do.',
        ),
        # Node.js and PM2
        (
            'pmloop',
            'bad',
            r'too many unstable restarts',
            'A PM2 program crashed again and again and was stopped',
            'PM2 gives up when a program keeps ending right after its start.',
            (
                'Read the other lines of this program for the reason, correct it, then start it with pm2 restart as the'
                ' account.'
            ),
        ),
        (
            'pmport',
            'bad',
            r'EADDRINUSE|address already in use',
            'A port is already in use',
            'Two copies of the program run, or another program has the port.',
            'Stop the second copy, or give this program another port.',
        ),
        (
            'cftunnel*',
            'warn',
            r'connIndex=|cloudflared|serve tunnel error|QUIC stream',
            'A Cloudflare Tunnel lost its connection for a moment',
            'The tunnel has several connections and renews a lost one on its own.',
            'Nothing to do if the site works. The Cloudflare page can watch the tunnels.',
        ),
        (
            'pmmod',
            'bad',
            r'cannot find (module|package)|ERR_MODULE_NOT_FOUND',
            'A Node.js program misses a package',
            'The packages were not installed after an update or a move.',
            'Run npm install in the folder of the program as the account.',
        ),
        (
            'pmref',
            'warn',
            r'ECONNREFUSED|ECONNRESET|ETIMEDOUT|socket hang up',
            'A program could not reach another service',
            'The database, Redis or a remote server did not answer.',
            'Check that the service in the example runs and that the port is right.',
        ),
        (
            'pmrej',
            'bad',
            r'unhandled ?promise ?rejection|unhandledRejection|uncaughtException',
            'A Node.js program has an error that nobody handles',
            'New Node.js versions stop the program in this case.',
            'Give the example to the developer.',
        ),
        (
            'jstype',
            'bad',
            r'\b(TypeError|ReferenceError|SyntaxError|RangeError):',
            'A program has a fault in its code',
            'The program used something that is not there.',
            'Give the example to the developer.',
        ),
        (
            'traceback',
            'bad',
            r'Traceback \(most recent call last\)',
            'A Python program has stopped with an error',
            'The reason is in the lines after this one in the file.',
            'Open the file and give the lines to the developer.',
        ),
        (
            'fatal',
            'bad',
            r'PHP (fatal|recoverable fatal) error|uncaught ',
            'A PHP page stopped with an error',
            'The visitor saw an empty or broken page.',
            (
                'The path in the example shows the plugin, theme or file. Update it, or turn it off to see if the site'
                ' works.'
            ),
        ),
    ]
]
KNOW = {k[0]: k for k in KNOWN}
MAILKNOWN = [KNOW[k] for k in ('mxblock', 'spf', 'ptr', 'grey', 'mlimit', 'mfull', 'muser', 'mconn', 'mtls')]


def explain(text):
    """The first entry of KNOWN that fits, or None. A full disk or quota in the answer of another mail server is not
    about this server."""
    text = text[:1000]
    return next((k for k in (MAILKNOWN if 'remote mail server' in text else KNOWN) if k[3].search(text)), None)


NUM = re.compile(r'(?<!on line )(?<!\.php:)(?<![\w.])\d[\d.,:]*(?![A-Za-z_])')
HEX = re.compile(r'0x[0-9a-fA-F]+|\b(?=[a-fA-F-]*\d)[0-9a-fA-F][0-9a-fA-F-]{7,}\b')
MAIL = re.compile(r'[^\s<>"\'(),;:=]+@[A-Za-z0-9.-]+')


def same(t):
    """The same text for equal errors: numbers, ids and addresses are taken out. Line numbers of code stay."""
    return HEX.sub('H', NUM.sub('N', HEX.sub('H', MAIL.sub('M', t[:600]))))


def sqlmask(q):
    """A database query with every value replaced by a question mark."""
    q = re.sub(r"'(?:[^'\\]|\\.|'')*(?:'|\\?$)|\"(?:[^\"\\]|\\.|\"\")*(?:\"|\\?$)", '?', q[:20000], flags=re.S)
    q = re.sub(r"/\*.*?(\*/|$)|(--|#)[^\n]*(\n|$)", ' ', q, flags=re.S)
    q = re.sub(r'\b0x[0-9a-fA-F]+\b|(?<![\w`.])-?\d+(?:\.\d+)?(?:e[+-]?\d+)?\b', '?', q)
    q = re.sub(r'\s+', ' ', q).strip(' ;')
    q = re.sub(r'\(\s*\?(?:\s*,\s*\?)+\s*\)', '(?, ...)', q)
    return re.sub(r'(\((?:\?|\?, \.\.\.)\))(?:\s*,\s*\((?:\?|\?, \.\.\.)\))+', r'\1, ...', q)


def mask(t):
    """core.hide() and the forms of secrets that are found in logs only."""
    t = re.sub(r'(?i)(\bsess_|\b[sr]k_(?:live|test)_|\bAKIA)[A-Za-z0-9,-]{8,}', r'\1[hidden]', str(t))
    t = re.sub(
        r'(?i)((?:pass(?:word|wd)?|pwd|secret|token|api_?key)[\w-]*(?:%3D|\]\s*=>\s*|\\?";s:\d+:\\?"))(?:(?!%26)[^\s"\'&;\\])+',
        r'\1[hidden]',
        t,
    )
    return core.hide(t)


def clean(t):
    """An example that may be shown: no visitor address, no referring page, no values of a query or of a failed call."""
    t = re.sub(r', referer: .*$', '', t)
    t = re.split(r'(?:\\n|\s)*Stack trace:', t, 1)[0]
    m = re.search(r'(?i)\b(for query|query:|SQL:)\s+', t)
    if m:
        t = t[: m.end()] + sqlmask(t[m.end() :])
    t = re.sub(r'(https?://[^\s?"\'<>]+)\?[^\s"\'<>]*', r'\1?...', t)
    return mask(re.sub(r'[\x00-\x1f\x7f]+', ' ', t[:1000]))


def tail(path, last, owners=None):
    """(bytes, was it cut, stat) of the end of a file or None. owners: user ids it may belong to, for files that
    customers control."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | (os.O_NOFOLLOW if owners else 0))
    except OSError:
        return None
    st = os.fstat(fd)
    if (st.st_mode & 0o170000) != 0o100000 or owners and st.st_uid not in owners:
        os.close(fd)
        return None
    with os.fdopen(fd, 'rb') as f:
        cut = st.st_size > last
        f.seek(max(0, st.st_size - last))
        b = f.read(last)
    return (b.split(b'\n', 1)[-1] if cut else b), cut, st


MONTH = {m: i for i, m in enumerate('Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec'.split(), 1)}
OFFSET = {}


def utc_shift(offset):
    """Seconds to add to a local time with this offset, such as +0200, or None."""
    m = re.match(r'([+-])(\d\d):?(\d\d)$', offset)
    if not m:
        return None
    seconds = int(m.group(2)) * 3600 + int(m.group(3)) * 60
    return seconds if m.group(1) == '-' else -seconds


def zone_shift(zone, t):
    """The same for a named zone at the time t. Changing TZ in this process would disturb the other threads."""
    p = subprocess.run(
        ['date', '-d', '@%d' % t, '+%z'],
        env={'TZ': zone, 'PATH': '/usr/bin:/bin'},
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    return utc_shift(p.stdout.decode('ascii', 'replace')) or 0


def stamp(y, mo, d, h, mi, s, zone=None):
    """Seconds since 1970. zone is None for the time of this server, a name such as Asia/Tokyo, or an offset such as
    +0200."""
    try:
        t = calendar.timegm((int(y), MONTH.get(mo) or int(mo), int(d), int(h), int(mi), int(s)))
    except ValueError:
        return 0
    if zone in ('UTC', 'GMT', 'Z'):
        return t
    shift = utc_shift(zone) if zone else None
    if shift is not None:
        return t + shift
    if (
        zone
        and re.match(r'^[A-Za-z_]+(/[A-Za-z0-9_+-]+){0,2}$', zone)
        and os.path.isfile('/usr/share/zoneinfo/' + zone)
    ):
        key = (zone, t // 86400)
        if key not in OFFSET:
            OFFSET[key] = zone_shift(zone, t)
    else:
        key = (zone, t // 3600)
        if key not in OFFSET:
            hour = key[1] * 3600
            OFFSET[key] = time.mktime(time.gmtime(hour)[:8] + (-1,)) - hour
    return t + OFFSET[key]


PHPLINE = re.compile(r'\[(\d\d)-(\w{3})-(\d{4}) (\d\d):(\d\d):(\d\d)(?: ([\w/+-]+))?\] (.*)')
APLINE = re.compile(
    r'\[\w{3} (\w{3}) (\d\d) (\d\d):(\d\d):(\d\d)(?:\.\d+)? (\d{4})\] \[([\w-]*):(\w+)\] (?:\[pid [^\]]*\] )?(.*)'
)
DBLINE = re.compile(r'(\d{4})-(\d\d)-(\d\d)[ T]+(\d?\d):(\d\d):(\d\d)(?:\.\d+)?(Z|[+-]\d\d:\d\d)? +\d+ \[(\w+)\] (.*)')
EXLINE = re.compile(r'(\d{4})-(\d\d)-(\d\d) (\d\d):(\d\d):(\d\d)(?:\.\d+)?(?: ([+-]\d{4}))? (?:\[\d+\] )?(.*)')
CPLINE = re.compile(r'\[(\d{4})-(\d\d)-(\d\d) (\d\d):(\d\d):(\d\d) ([+-]\d{4})\] (\w+) (.*)')
PMLINE = re.compile(r'(\d{4})-(\d\d)-(\d\d)[T ](\d\d):(\d\d):(\d\d)[^ ]*:? (.*)')


def php_level(t):
    if re.match(r'(PHP )?(Fatal|Parse|Recoverable|Core error|Compile error)', t):
        return 'bad'
    if re.match(r'(PHP )?(Notice|Deprecated|Strict)', t):
        return 'grey'
    return 'warn'


# PHP writes a second line about the same failure
TWICE = re.compile(r'(PHP )?Warning: +(require(_once)?\(.*no such file|include(_once)?\(\): failed opening)', re.I)


def p_php(l):
    """Like every parser here: (time or 0, level, source, text), or None for a line that does not count."""
    m = PHPLINE.match(l)
    if not m or TWICE.match(m[8]):
        return None
    return stamp(m[3], m[2], m[1], m[4], m[5], m[6], m[7]), php_level(m[8]), 'php', m[8]


def p_apache(l):
    m = APLINE.match(l)
    if not m:
        return None
    module, severity, text = m[7], m[8], m[9]
    if severity in ('info', 'debug') or severity.startswith('trace') or module.startswith('security'):
        return None
    if severity == 'notice' and 'exit signal' not in text:
        return None
    at = stamp(m[6], m[1], m[2], m[3], m[4], m[5])
    text = re.sub(r'\[(client|remote) [^\]]*\] ', '', text)
    php = re.search(r"Got error '(?:PHP message: )?(PHP .*)", text)
    if php:
        return at, php_level(php[1]), 'php', php[1]
    return at, 'bad' if severity in ('emerg', 'alert', 'crit') else 'warn', 'apache', text


def p_fpm(l):
    m = re.match(r'\[(\d\d)-(\w{3})-(\d{4}) (\d\d):(\d\d):(\d\d)(?:\.\d+)?\] (WARNING|ERROR|ALERT): (.*)', l)
    if not m:
        return None
    text = re.sub(r'child \d+ ', 'child ', m[8])
    return stamp(m[3], m[2], m[1], m[4], m[5], m[6]), 'warn' if m[7] == 'WARNING' else 'bad', 'fpm', text


def p_db(l):
    m = DBLINE.match(l)
    level = {'warning': 'warn', 'error': 'bad'}.get(m[8].lower()) if m else None
    return (stamp(*m.groups()[:7]), level, 'db', m[9]) if level else None


def p_exim(l):
    if ' == ' not in l and ' ** ' not in l:
        return None
    m = EXLINE.match(l)
    if not m:
        return None
    why = re.search(r'(?: defer \(-?\d+\)|T=[^:]*|R=[^:]*|\*\* [^:]*):\s*(.*)', m[8])
    sender = re.search(r'F=<[^@>]*@([\w.-]+)>', m[8])
    text = '%s: %s%s' % (
        'Waiting' if ' == ' in l else 'Not delivered',
        why[1] if why else 'no reason given',
        ' [from %s]' % sender[1] if sender else '',
    )
    return stamp(*m.groups()[:7]), 'warn', 'mail', text


def p_panic(l):
    m = EXLINE.match(l)
    return (stamp(*m.groups()[:7]), 'bad', 'mail', m[8]) if m else None


def p_cpanel(l):
    m = CPLINE.match(l)
    if not m or m[8] == 'info':
        return None
    return stamp(*m.groups()[:7]), 'warn' if m[8] == 'warn' else 'bad', 'cpanel', m[9]


def p_pm2log(l):
    m = PMLINE.match(l)
    if not m or not re.search(r'unstable restarts|PM2 error: +\S', l):
        return None
    return stamp(*m.groups()[:6]), 'warn', 'pm2', m[7]


def p_pm2app(l):
    l = re.sub(r'\x1b\[[0-9;]*m', '', l)
    if (
        not re.search(r'(?i:error|exception|fatal|fail|traceback|cannot|refused|denied)|\bE[A-Z]{4,}\b', l)
        or re.match(r'\s+at |\s*[\^~]+\s*$|\s*(errno|code|syscall|path|port|address): ', l)
        or re.search(r'^\S* ?(INF|INFO|DEBUG|DBG)\b', l)
    ):
        return None
    m = PMLINE.match(l)
    return (stamp(*m.groups()[:6]), 'warn', 'pm2', m[7]) if m else (0, 'warn', 'pm2', l.strip())


class Map:
    """Finds the site and the account that a line belongs to."""

    def __init__(self):
        self.sites = core.sites()
        self.accounts = core.accounts()
        self.roots = {}
        self.pools = {}
        self.user = {}
        self.home = {}
        rank = ['parked', 'sub', 'addon', 'main']
        for s in sorted(self.sites, key=lambda s: rank.index(s['kind']) if s['kind'] in rank else 0):
            self.user[s['domain']] = s['user']
            self.pools[re.sub(r'\W', '_', s['domain'])] = s['domain']
            self.roots[s['root'].rstrip('/')] = s['domain']

    def homes(self):
        if not self.home:
            for u in self.accounts:
                try:
                    p = pwd.getpwnam(u)
                    self.home[u] = (p.pw_dir, p.pw_uid)
                except KeyError:
                    pass
        return self.home

    def path(self, t):
        m = re.search(r'/home\d*/([a-z][a-z0-9_-]{0,31})/[^\s:,\'"()]*', t)
        if not m or m[1] not in self.accounts:
            return '', ''
        p = m[0].rstrip('/')
        while p.count('/') > 2:
            if p in self.roots:
                return self.roots[p], m[1]
            p = p.rpartition('/')[0]
        return '', m[1]

    def who(self, src, t):
        if src == 'fpm':
            m = re.search(r'\[?pool ([\w-]+)\]?', t)
            d = m and self.pools.get(re.sub(r'\W', '_', m[1]))
            if d:
                return d, self.user[d]
        if src == 'db':
            m = re.search(r"(?:user:? |db: )'([a-z][a-z0-9]*)_", t)
            u = m and next((a for a in self.accounts if a[:16] == m[1] or a[:8] == m[1]), '')
            if u:
                return '', u
        if src == 'mail':
            m = re.search(r'\[from ([\w.-]+)\]', t)
            if m and m[1].lower() in self.user:
                return m[1].lower(), self.user[m[1].lower()]
        d, u = self.path(t)
        if not u:
            m = re.search(r'referer: https?://([\w.-]+)' if src != 'cpanel' else r'https?://([\w.-]+)', t)
            h = m and re.sub(r'^www\.', '', m[1].lower())
            if h in self.user:
                return h, self.user[h]
        return d, u


def server_logs(deep, only):
    """The server's own logs as [(path, parser, bytes to read, owners, site, user)]"""
    mb = 1 << 20
    logs = [(APACHE, p_apache, (96 if deep else 16) * mb)]
    for v in core.php_versions():
        logs.append(('%s/%s/root/usr/var/log/php-fpm/error.log' % (EA, v), p_fpm, (32 if deep else 2) * mb))
    if not only:
        db = dbfile()
        if db:
            logs.append((db, p_db, (32 if deep else 2) * mb))
        logs += [
            (CPANEL, p_cpanel, (32 if deep else 2) * mb),
            (EXIM + 'mainlog', p_exim, (64 if deep else 4) * mb),
            (EXIM + 'paniclog', p_panic, mb),
        ]
    return [log + (None, '', '') for log in logs]


def customer_logs(m, only):
    """Logs in the accounts and PM2 logs of root as [(path, parser, owners, site, user)], newest first"""
    try:
        nobody = {pwd.getpwnam('nobody').pw_uid}
    except KeyError:
        nobody = set()
    since = time.time() - WEEK
    homes = m.homes()
    found = []
    seen = set()

    def add(path, parse, owners, site, user):
        try:
            st = os.lstat(path)
        except OSError:
            return
        if st.st_size and st.st_mtime > since and path not in seen:
            seen.add(path)
            found.append((st.st_mtime, (path, parse, owners, site, user)))

    for s in m.sites:
        if s['user'] not in homes or only and s['domain'] != only:
            continue
        site = m.roots.get(s['root'].rstrip('/'), s['domain'])
        for sub in ('', '/wp-admin'):
            add(s['root'] + sub + '/error_log', p_php, {homes[s['user']][1]} | nobody, site, s['user'])
    for user, (home, uid) in homes.items():
        if only and user != m.user.get(only):
            continue
        for folder, end, parse in (
            (home + '/logs', '.php.error.log', p_php),
            (home + '/.pm2/logs', '-error.log', p_pm2app),
        ):
            try:
                names = [e.name for e in itertools.islice(os.scandir(folder), 5000)]
            except OSError:
                continue
            for name in names:
                if not name.endswith(end):
                    continue
                site = m.pools.get(re.sub(r'\W', '_', name[: -len(end)]), '') if parse is p_php else ''
                if not only or site == only:
                    add(folder + '/' + name, parse, {uid}, site, user)
        if not only:
            add(home + '/.pm2/pm2.log', p_pm2log, {uid}, '', user)
    if not only:
        add('/root/.pm2/pm2.log', p_pm2log, {0}, '', 'root')
        for path in glob.glob('/root/.pm2/logs/*-error.log'):
            add(path, p_pm2app, {0}, '', 'root')
    return [log for _at, log in sorted(found, key=lambda x: -x[0])]


def in_turn(logs):
    """Puts everything after the 25 newest logs of an account at the end, so that one account cannot use all the time."""
    count = {}
    first = []
    later = []
    for log in logs:
        user = log[4]
        count[user] = count.get(user, 0) + 1
        (first if count[user] <= 25 else later).append(log)
    return first + later


def files(m, deep, only=None):
    """[(path, parser, bytes to read, owners, site, user)] with the server's own logs first, then the customers'
    files, newest first. Also the number left out."""
    logs = in_turn(customer_logs(m, only))
    most = 5000 if deep else 300
    if deep:
        part = 2 << 20
    elif len(logs) < 80:
        part = 256 << 10
    else:
        part = 64 << 10
    mine = [(path, parse, part, owners, site, user) for path, parse, owners, site, user in logs[:most]]
    return server_logs(deep, only) + mine, max(0, len(logs) - most)


def dbfile():
    """The error log of the database from its settings, without asking the database."""
    try:
        settings = core.run('my_print_defaults', 'mysqld', 'mariadb', 'mysqld_safe', limit=10)
    except core.Problem:
        settings = ''
    logs = re.findall(r'(?m)^--log[-_]error=(\S+)', settings)
    data = (re.findall(r'(?m)^--datadir=(\S+)', settings) or ['/var/lib/mysql'])[-1]
    if logs:
        path = os.path.join(data, logs[-1])
        return path + '.err' if not os.path.exists(path) and os.path.exists(path + '.err') else path
    found = glob.glob(data + '/*.err')
    if found:
        return max(found, key=os.path.getmtime)
    return '/var/log/mysqld.log' if os.path.exists('/var/log/mysqld.log') else ''


def cleared():
    """When the list was last cleared, or 0"""
    return core.read(CLEARED, {}).get('at', 0)


def empty(path, owners, copy):
    """Saves a packed copy of a log and empties it. False if there is nothing to do. A file of a customer has to belong
    to the account and must have only one name."""
    fd = os.open(path, os.O_RDWR | os.O_NONBLOCK | (os.O_NOFOLLOW if owners else 0))
    with os.fdopen(fd, 'r+b', buffering=0) as log:
        st = os.fstat(fd)
        if (st.st_mode & 0o170000) != 0o100000 or owners and (st.st_uid not in owners or st.st_nlink != 1):
            raise OSError('not a log of this account')
        if not st.st_size:
            return False
        with gzip.open(copy, 'xb', compresslevel=1) as out:
            shutil.copyfileobj(log, out, 1 << 20)
        log.truncate(0)
    return True


def clear():
    """Empties all logs of the list. The mail log stays as the record of all mail, and cPanel protects its own log: the
    list only leaves out what is older than now. Returns (logs emptied, logs that could not be emptied, folder of the copies).
    """
    logs = [
        (log[0], log[3])
        for log in files(Map(), True)[0]
        if log[0] not in (EXIM + 'mainlog', CPANEL) and os.path.exists(log[0])
    ]
    need = sum(os.lstat(os.path.realpath(p)).st_size for p, _owners in logs)
    os.makedirs(COPIES, 0o700, exist_ok=True)
    if shutil.disk_usage(COPIES).free < need + (1 << 30):
        raise core.Problem('There is not enough free space for the copies. Nothing was cleared.')
    folder = '%s/%s' % (COPIES, time.strftime('%Y%m%d-%H%M%S'))
    os.mkdir(folder, 0o700)
    done = 0
    failed = 0
    for i, (path, owners) in enumerate(logs):
        name = re.sub(r'[^A-Za-z0-9._-]', '_', path.strip('/'))[-150:]
        try:
            done += empty(path, owners, '%s/%04d-%s.gz' % (folder, i, name))
        except OSError:
            failed += 1
    core.save(CLEARED, {'at': time.time()})
    for old in sorted(os.listdir(COPIES))[:-3]:
        shutil.rmtree(COPIES + '/' + old, ignore_errors=True)
    return done, failed, folder


def printable(path):
    # WHM's JSON reader fails on lone surrogates
    return path.encode('utf-8', 'surrogateescape').decode('utf-8', 'replace')


class Groups:
    """Equal errors put together. The limits keep one noisy account from filling the memory."""

    def __init__(self, deep):
        self.all = {}
        self.lost = set()
        self.kinds = {}
        self.most = 20000 if deep else 4000
        self.most_of_user = 1000 if deep else 200

    def get(self, owner, path, site, user, error):
        """The group of an error, or None if there are too many. owner: the account whose file it is, or ''"""
        at, level, src, text, rough = error
        key = '%s|%s|%s|%s' % (src, site, user, same(text))
        if key in self.all:
            return self.all[key]
        self.kinds[owner] = self.kinds.get(owner, 0) + 1
        if len(self.all) >= self.most or owner and self.kinds[owner] > self.most_of_user:
            if len(self.lost) < 100000:
                self.lost.add(key)
            return None
        self.all[key] = {
            'src': src,
            'site': site,
            'user': user,
            'level': level,
            'text': text,
            'file': printable(path),
            'first': at,
            'last': at,
            'n': [0, 0, 0],
            'rough': rough,
        }
        return self.all[key]


def read_log(log, m, groups, start, limit):
    """Reads one log from its end into groups. None if it cannot be read, otherwise {'done': the time was enough,
    'whole': all 7 days were read, 'oldest', 'hour' and 'day': fatal PHP errors in the last hour and in the 23 before}
    """
    path, parse, most, owners, site, owner = log
    got = tail(path, most, owners)
    if not got:
        return None
    data, cut, st = got
    lines = data.split(b'\n')
    data = got = None  # a deep reading of a big log would need the memory twice
    if parse is p_apache:
        lines = [l for l in lines if b'ModSecurity' not in l]
    hour_ago, day_ago, week_ago = start - 3600, start - 86400, max(start - WEEK, cleared())
    out = {'done': True, 'oldest': st.st_mtime, 'hour': 0, 'day': 0}
    known = {}
    too_old = 0
    for i in range(len(lines) - 1, -1, -1):
        if not lines[i]:
            continue
        if not i & 31 and time.time() - start > limit:
            out['done'] = False
            break
        error = parse(lines[i][:3000].decode('utf-8', 'replace'))
        if not error:
            continue
        at, level, src, text = error
        rough = not at
        if rough:
            at = st.st_mtime
        if at <= week_ago:
            too_old += 1
            if too_old > 200:
                cut = False
                break
            continue
        too_old = 0
        if at > start + 86400:
            continue
        out['oldest'] = min(out['oldest'], at)
        g = known.get(text)
        if g is None:
            of_site, of_user = (site, owner) if site or src == 'pm2' else m.who(src, text)
            if owner and of_user != owner:
                of_site, of_user = '', owner
            g = groups.get(owner, path, of_site, of_user, (at, level, src, text, rough))
            if g is None:
                continue
            if len(known) < 50000:
                known[text] = g
        g['n'][2] += 1
        g['n'][1] += at > day_ago
        g['n'][0] += at > hour_ago
        g['first'] = min(g['first'], at)
        if at > g['last']:
            g.update(last=at, text=text, file=printable(path))
        if src == 'php' and level == 'bad':
            out['hour'] += at > hour_ago
            out['day'] += day_ago < at <= hour_ago
    out['whole'] = out['done'] and not cut
    return out


def merge_known(groups):
    """Gives each group its explanation and joins groups that the list of known errors treats as one."""
    out = {}
    names = {}
    for key, g in groups.items():
        text = key.split('|', 3)[3]
        if text not in names:
            names[text] = explain(g['text'])
        known = names[text]
        g['known'] = ''
        if known:
            name, joined, level = known[:3]
            g['known'] = name
            if g['level'] != 'grey' or level == 'bad':
                g['level'] = level
            if joined:
                key = '%s|%s|%s|%s' % (g['src'], g['site'], g['user'], name)
        o = out.setdefault(key, g)
        if o is g:
            continue
        if g['last'] > o['last']:
            o.update(last=g['last'], text=g['text'], file=g['file'])
        o['first'] = min(o['first'], g['first'])
        o['n'] = [a + b for a, b in zip(o['n'], g['n'])]
    return list(out.values())


def scan(deep=False, only=None, limit=1.8):
    """All errors of the last 7 days that the limits allow: {'at', 'took', 'groups', 'cut': [[file, oldest time
    read]], 'left': files not read, 'rise': [fatal PHP errors in the last hour, usual number]}"""
    start = time.time()
    m = Map()
    if only:
        only = next((m.roots[s['root'].rstrip('/')] for s in m.sites if s['domain'] == only), only)
    todo, left = files(m, deep, only)
    found = Groups(deep)
    cut = []
    read = 0
    this_hour = 0
    usual = 0.0
    for i, log in enumerate(todo):
        if time.time() - start > limit:
            left += len(todo) - i
            break
        r = read_log(log, m, found, start, limit)
        if not r:
            continue
        read += 1
        if not r['whole']:
            cut.append([printable(log[0]), int(r['oldest'])])
        hours = 23 if r['whole'] else min(23, (start - 3600 - r['oldest']) / 3600)
        hours = min(hours, (start - 3600 - cleared()) / 3600)
        if hours >= 2:
            this_hour += r['hour']
            usual += r['day'] / hours
        if not r['done']:
            left += len(todo) - i - 1
            break
    rank = {'bad': 0, 'warn': 1, 'grey': 2}
    groups = sorted(merge_known(found.all), key=lambda g: (rank[g['level']], -g['n'][1], -g['n'][2]))
    for g in groups[:1500]:
        g.update(text=clean(g['text']), first=int(g['first']), last=int(g['last']))
    if only:
        groups = [g for g in groups if g['site'] == only]
    return {
        'at': int(start),
        'took': round(time.time() - start, 2),
        'deep': deep,
        'groups': groups[:1500],
        'more': max(0, len(groups) - 1500) + len(found.lost),
        'cut': cut,
        'left': left,
        'read': read,
        'rise': [this_hour, round(usual, 1)],
    }
