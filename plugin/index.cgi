#!/usr/local/cpanel/3rdparty/bin/perl
# WeAreBoss - WHM page. The menu on the left has sections, and each tab of a section is one view of a page.
# Pages without an entry in %view are written in Python, see docs/pages.md.
use strict;
use warnings;
use lib '/usr/local/cpanel';

use Whostmgr::ACLS          ();
use Whostmgr::HTMLInterface ();
use Cpanel::Form            ();
use Cpanel::JSON            ();
use Cpanel::SafeRun::Object ();
use MIME::Base64            ();

my $HOME = '/usr/local/cpanel/whostmgr/docroot/cgi/weareboss';

my %author = (
    name   => 'Rahul Verma',
    user   => 'veerahulverma',
    github => 'https://github.com/veerahulverma',
);

# Each tab: page, tab name inside the page, title
my @menu = (
    [
        '',
        {
            key  => 'dashboard',
            name => 'Dashboard',
            text => 'The state of this server and what needs attention.',
            tabs => [ [ 'dashboard', '', '' ] ],
        },
        {
            key  => 'problems',
            name => 'Problems',
            text => 'Errors in one list, and help to find the cause.',
            tabs => [
                [ 'debug', 'errors', 'Errors' ],
                [ 'debug', 'site',   'Site not working' ],
                [ 'debug', 'slow',   'Server slow' ],
                [ 'debug', 'report', 'Support report' ],
            ],
        },
    ],
    [
        'Websites',
        {
            key  => 'sites',
            name => 'Sites and SSL',
            text => 'Which sites open, their certificates and the way to https.',
            tabs =>
              [ [ 'sites', 'all', 'All sites' ], [ 'sites', 'ssl', 'Certificates' ], [ 'https', '', 'HTTPS redirect' ] ],
        },
        {
            key  => 'wordpress',
            name => 'WordPress',
            text => 'Every WordPress site, its version, updates and plugins.',
            tabs => [ [ 'wordpress', 'all', 'All sites' ], [ 'wordpress', 'updates', 'Updates' ], [ 'wordpress', 'install', 'New site' ] ],
        },
        {
            key  => 'php',
            name => 'PHP',
            text => 'Versions, limits and extensions.',
            tabs => [ [ 'sites', 'php', 'PHP of each site' ], [ 'programs', 'php', 'Versions and extensions' ] ],
        },
        {
            key  => 'speed',
            name => 'Speed',
            text => 'Fit Apache, PHP and the database to this server.',
            tabs => [
                [ 'speed',    'profiles', 'Profiles' ],
                [ 'speed',    'custom',   'Own numbers' ],
                [ 'speed',    'site',     'One site' ],
                [ 'programs', 'cache',    'Cache per account' ],
                [ 'speed',    'times',    'Speed test' ],
            ],
        },
    ],
    [
        'Security',
        {
            key  => 'protection',
            name => 'Protection',
            text => 'Sign-in, updates and the safe settings of each service.',
            tabs => [ [ 'security', '', 'Settings' ], [ 'sites', 'safety', 'Private files' ] ],
        },
        {
            key  => 'malware',
            name => 'Malware',
            text => 'Look for harmful files in the accounts, and what was found.',
            tabs => [ [ 'malware', 'home', 'Overview' ], [ 'malware', 'files', 'Harmful files' ], [ 'malware', 'ignore', 'Ignored files' ] ],
        },
        {
            key  => 'firewall',
            name => 'Firewall',
            text => 'Which ports are open, and which domains open WHM and cPanel.',
            tabs => [ [ 'openports', '', 'Open ports' ], [ 'ports', '', 'WHM and cPanel sign-in' ] ],
        },
        {
            key  => 'cloudflare',
            name => 'Cloudflare',
            text => 'The address list for the firewall, and the tunnels.',
            tabs => [ [ 'cloudflare', '', '' ] ],
        },
    ],
    [
        'Server',
        {
            key  => 'programs',
            name => 'Programs',
            text => 'What this server has and what it could use.',
            tabs => [ [ 'programs', 'list', 'Programs' ], [ 'plugins', '', 'WHM plugins' ] ],
        },
        {
            key  => 'monitor',
            name => 'Monitor',
            text => 'How busy the server was, up to a month back.',
            tabs => [ [ 'monitor', 'day', '24 hours' ], [ 'monitor', 'week', '7 days' ], [ 'monitor', 'month', '30 days' ] ],
        },
        {
            key  => 'services',
            name => 'Services',
            text => 'Running services, the database and the disks.',
            tabs => [
                [ 'debug', 'services', 'Services' ],
                [ 'debug', 'database', 'Database' ],
                [ 'debug', 'disk',     'Disk space' ],
            ],
        },
        {
            key  => 'mail',
            name => 'Mail',
            text => 'Waiting mail, who sends how much, and whether others accept it.',
            tabs => [
                [ 'mails', 'home',  'Overview' ],
                [ 'mails', 'queue', 'Waiting mail' ],
                [ 'mails', 'send',  'Who sends' ],
                [ 'mails', 'dns',   'Domain records' ],
                [ 'mails', 'lists', 'Blocklists' ],
            ],
        },
        {
            key  => 'backups',
            name => 'Backups',
            text => 'Who has a good backup, and how to get something back.',
            tabs => [
                [ 'backups', 'overview', 'Overview' ],
                [ 'backups', 'accounts', 'Accounts' ],
                [ 'backups', 'made',     'Copies made here' ],
            ],
        },
    ],
    [
        'WeAreBoss',
        {
            key  => 'settings',
            name => 'Settings',
            text => 'Alerts, the weekly report, what was changed, and updates.',
            tabs => [
                [ 'settings', 'alerts',  'Alerts' ],
                [ 'settings', 'weekly',  'Weekly report' ],
                [ 'settings', 'history', 'History' ],
                [ 'about',    '',        'About and updates' ],
            ],
        },
    ],
);

# What a page shows when the address names no tab
my %first_tab = (
    backups   => 'overview',
    debug     => 'errors',
    mails     => 'home',
    malware   => 'home',
    monitor   => 'day',
    programs  => 'list',
    settings  => 'alerts',
    sites     => 'all',
    speed     => 'profiles',
    wordpress => 'all',
);

my %view = (
    ports      => [ \&load_ports,      \&show_ports ],
    security   => [ \&load_guard,      \&show_security ],
    openports  => [ \&load_guard,      \&show_openports ],
    https      => [ \&load_https,      \&show_https ],
    cloudflare => [ \&load_cloudflare, \&show_cloudflare ],
    about      => [ \&load_about,      \&show_about ],
);

Whostmgr::ACLS::init_acls();
if ( !Whostmgr::ACLS::hasroot() ) {
    print "Status: 403\r\nContent-type: text/plain\r\n\r\nOnly root can open this page.\n";
    exit;
}

my ( %section_of, %is_page );
for my $group (@menu) {
    my ( undef, @sections ) = @$group;
    for my $section (@sections) {
        for my $tab ( @{ $section->{'tabs'} } ) {
            $section_of{"$tab->[0]:$tab->[1]"} = $section;
            $is_page{ $tab->[0] } = 1;
        }
    }
}

my $form    = Cpanel::Form::parseform();
my $is_post = ( $ENV{'REQUEST_METHOD'} // '' ) eq 'POST';
my $action  = $is_post ? $form->{'do'} // '' : '';
my $page    = $is_page{ $form->{'page'} // '' } ? $form->{'page'} : 'dashboard';

# app.js asks for the content only, so WHM's own frame is loaded once
my $is_part = delete $form->{'part'};

# Shown above the page
my ( $error, $success, $warning );

# ---- Helpers

sub esc {
    my $text = shift // '';
    $text =~ s/&/&amp;/g;
    $text =~ s/</&lt;/g;
    $text =~ s/>/&gt;/g;
    $text =~ s/"/&quot;/g;
    return $text;
}

sub slurp_path {
    my ($path) = @_;
    open my $file, '<', $path or return '';
    local $/;
    return scalar <$file> // '';
}

sub slurp {
    my ($name) = @_;
    return slurp_path("$HOME/$name");
}

sub installed_version {
    return slurp('VERSION') =~ s/\s+//gr;
}

# After a change the browser is sent to a fresh address, so a reload never sends the change twice.
sub redirect {
    my ($query) = @_;
    $query .= '&part=1' if $is_part;
    print "Status: 303\r\nLocation: index.cgi?$query\r\n\r\n";
    exit;
}

sub tool {
    my ( $file, $args, $input ) = @_;
    my $run = Cpanel::SafeRun::Object->new(
        program => "$HOME/$file",
        args    => $args,
        stdin   => $input // '',
        timeout => 90,
    );
    if ( $run->CHILD_ERROR() ) {
        my $why = $run->stderr() // '';
        $why = 'The command did not finish.' if $why !~ /\S/ || $why =~ /^Traceback /m;
        return ( undef, $why );
    }

    my $data = eval { Cpanel::JSON::Load( $run->stdout() ) };
    return ( undef, 'The command gave no readable answer.' ) if !ref $data;
    return ( $data, undef );
}

# These programs can report a problem inside a readable answer.
sub tool_with_error {
    my ( $data, $problem ) = tool(@_);
    return ( $data, $problem || ( $data && $data->{'error'} ) );
}

sub engine {
    my ( $command, $input ) = @_;
    return tool( 'engine.py', [$command], $input );
}

sub tasks {
    my ( $args, $input ) = @_;
    return tool_with_error( 'tasks.py', $args, $input );
}

sub guard {
    my ( $args, $input ) = @_;
    return tool_with_error( 'guard.py', $args, $input );
}

sub updater {
    my (@args) = @_;
    return tool_with_error( 'updater.py', \@args );
}

sub pill {
    my ( $text, $kind ) = @_;
    my $class = $kind ? "pill $kind" : 'pill';
    return qq{<span class="$class">$text</span>};
}

# Turns something on or off as soon as it is clicked
sub toggle {
    my ( $command, $label, $on, %with ) = @_;
    my $checked = $on ? 'true' : 'false';
    my $attr    = $with{'ask'} ? ' data-ask="' . esc( $with{'ask'} ) . '"' : '';
    $attr .= ' disabled' if $with{'off'};
    my $action = $on ? 'Turn off' : 'Turn on';
    return qq{<button class="switch" role="switch" aria-checked="$checked" name="do" value="$command"}
      . qq{ aria-label="$label" data-action="$action"$attr><i></i></button>};
}

sub note {
    my ( $kind, $html ) = @_;
    print qq{<div class="note $kind" role="status">$html</div>};
}

# ---- Frame around every page

my $DATA = '/var/cpanel/weareboss';

my %icon = (
    dashboard  => '<rect x="3" y="3" width="7" height="9" rx="1"/><rect x="14" y="3" width="7" height="5" rx="1"/><rect x="14" y="12" width="7" height="9" rx="1"/><rect x="3" y="16" width="7" height="5" rx="1"/>',
    problems   => '<path d="M12 3 2.5 20h19L12 3z"/><path d="M12 10v4M12 17v.01"/>',
    sites      => '<circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3c3 3 3 15 0 18M12 3c-3 3-3 15 0 18"/>',
    php        => '<path d="m8 7-5 5 5 5M16 7l5 5-5 5M14 4l-4 16"/>',
    speed      => '<path d="M4 18a9 9 0 1 1 16 0"/><path d="m12 14 4-5"/>',
    protection => '<path d="M12 3 4 6v6c0 5 3.5 7.7 8 9 4.5-1.3 8-4 8-9V6l-8-3z"/><path d="m9 12 2 2 4-4"/>',
    wordpress  => '<circle cx="12" cy="12" r="9"/><path d="m5.5 9 4 10 2.5-7 2.5 7 4-10M4.5 9h4M10 9h4"/>',
    malware    => '<rect x="8" y="7" width="8" height="12" rx="4"/><path d="M12 11v8M9 4l1.5 3M15 4l-1.5 3M4 9l4 2M20 9l-4 2M3 14h5M16 14h5M4 20l4-3M20 20l-4-3"/>',
    monitor    => '<path d="M4 4v16h16"/><path d="m7 15 4-5 3 3 5-7"/>',
    firewall   => '<rect x="3" y="4" width="18" height="16" rx="1"/><path d="M3 9.3h18M3 14.7h18M9 4v5.3M15 9.3v5.4M9 14.7V20"/>',
    cloudflare => '<path d="M7 18h10a4 4 0 0 0 .6-7.95A6 6 0 0 0 6.2 9.1 4.5 4.5 0 0 0 7 18z"/>',
    programs   => '<path d="m12 3 8 4.5v9L12 21l-8-4.5v-9L12 3z"/><path d="m4 7.5 8 4.5 8-4.5M12 12v9"/>',
    services   => '<rect x="3" y="4" width="18" height="7" rx="1"/><rect x="3" y="13" width="18" height="7" rx="1"/><path d="M7 7.5v.01M7 16.5v.01"/>',
    mail       => '<rect x="3" y="5" width="18" height="14" rx="1"/><path d="m3 7 9 6 9-6"/>',
    backups    => '<path d="M4 12a8 8 0 1 1 2.5 5.8"/><path d="M4 20v-4.5h4.5M12 8v4l3 2"/>',
    settings   => '<path d="M4 7h10M18 7h2M4 17h2M10 17h10"/><circle cx="16" cy="7" r="2"/><circle cx="8" cy="17" r="2"/>',
);

sub icon {
    my ($key) = @_;
    return qq{<svg class="ico" viewBox="0 0 24 24" aria-hidden="true">$icon{$key}</svg>};
}

sub address {
    my ($tab) = @_;
    return "index.cgi?page=$tab->[0]" . ( $tab->[1] ? "&amp;tab=$tab->[1]" : '' );
}

sub load_file {
    my ($file) = @_;
    return -s $file ? eval { Cpanel::JSON::Load( slurp_path($file) ) } : undef;
}

# What the last check found, counted for each section
sub open_issues {
    my $checks = load_file("$DATA/checks.json");
    my $hidden = load_file("$DATA/hidden.json") // {};
    my %count;
    return \%count if ref $checks ne 'HASH' || ref $hidden ne 'HASH';

    for my $issue ( @{ $checks->{'issues'} // [] } ) {
        next if $hidden->{ $issue->{'id'} };
        my $tab     = $issue->{'query'}{'tab'} // $first_tab{ $issue->{'page'} } // '';
        my $section = $section_of{"$issue->{'page'}:$tab"} or next;
        $count{ $section->{'key'} }{'n'}++;
        $count{ $section->{'key'} }{'bad'} = 1 if $issue->{'level'} eq 'bad';
    }
    return \%count;
}

sub show_menu {
    my ($here) = @_;
    my $count = open_issues();

    print '<nav class="side" id="wab-menu" aria-label="WeAreBoss"><p class="brand">'
      . slurp('icon.svg')
      . '<b>WeAreBoss</b><span>'
      . esc( installed_version() )
      . '</span></p>';
    for my $group (@menu) {
        my ( $title, @sections ) = @$group;
        print '<div class="side-group">';
        print "<p>$title</p>" if $title;
        for my $section (@sections) {
            my $key     = $section->{'key'};
            my $current = $section == $here ? ' class="on" aria-current="page"' : '';
            print qq{<a href="} . address( $section->{'tabs'}[0] ) . qq{" data-key="$key"$current>};
            print icon($key) . "<span>$section->{'name'}</span>";
            if ( my $found = $count->{$key} ) {
                my $kind = $found->{'bad'} ? 'bad' : 'warn';
                print qq{<i class="count $kind" title="Needs attention">$found->{'n'}</i>};
            }
            print '</a>';
        }
        print '</div>';
    }
    print '</nav>';
}

sub show_head {
    my ( $here, $tab ) = @_;
    my @tabs = @{ $here->{'tabs'} };

    print qq{<header class="head"><h2 id="wab-title" tabindex="-1">$here->{'name'}</h2><p>$here->{'text'}</p></header>};
    return if @tabs < 2;

    print '<nav class="tabs" aria-label="' . $here->{'name'} . '">';
    for my $entry (@tabs) {
        my $current = $entry->[0] eq $page && $entry->[1] eq $tab ? ' class="on" aria-current="page"' : '';
        print '<a href="' . address($entry) . qq{"$current>$entry->[2]</a>};
    }
    print '</nav>';
}

sub show_notes {
    if ($error) {
        my $lead = $page eq 'ports' && $action eq 'save' ? 'Nothing was saved. ' : '';
        note( 'bad', $lead . esc($error) );
    }
    note( 'ok',   esc($success) ) if $success;
    note( 'warn', esc($warning) ) if $warning;
}

# ---- Pages written in Python

sub load_python_page {
    my $request = Cpanel::JSON::Dump( { post => $is_post ? 1 : 0, form => {%$form} } );
    ( my $data, $error ) = tool( "$page.py", ['page'], $request );
    return if !$data;

    my $target = $data->{'go'};
    redirect("page=$target") if $target && $target =~ /^[a-z]+(&[a-z]+=[A-Za-z0-9._%-]*)*\z/;

    $success = $data->{'ok'};
    $warning = $data->{'warn'};
    $error ||= $data->{'bad'};
    return $data;
}

sub show_python_page {
    my ($data) = @_;
    print $data->{'html'} if defined $data->{'html'};
}

# ---- Access: WHM and cPanel

my @port_modes = ( [ allow => 'Allow' ], [ host => 'Host only' ], [ block => 'Block' ] );
my @ports      = ( [ whm => 'WHM (2087)' ], [ cpanel => 'cPanel (2083)' ] );

sub load_ports {
    ( my $data, $error ) = engine('status');
    return $data if !$data || $action ne 'save';

    my %rules;
    for my $domain ( @{ $data->{'domains'} } ) {
        for my $port (qw(whm cpanel)) {
            $rules{$domain}{$port} = $form->{"$port:$domain"} // $data->{'rules'}{$domain}{$port} // 'allow';
        }
    }

    my ( $saved, $problem ) = engine( 'save', Cpanel::JSON::Dump( { rules => \%rules } ) );
    if ($problem) {
        $error = $problem;
        return $data;
    }
    $success = 'Saved. The rules are working now.';
    return $saved;
}

sub show_ports {
    my ($data) = @_;
    my $host = esc( $data->{'host'} );

    print '<dl class="key">'
      . '<div><dt>Allow</dt><dd>Opens on the domain and its subdomains.</dd></div>'
      . '<div><dt>Host only</dt><dd>Opens on the main domain only. Its subdomains are blocked.</dd></div>'
      . '<div><dt>Block</dt><dd>Blocked on the domain and its subdomains.</dd></div>'
      . "</dl>\n";
    print qq{<p class="hint"><b>$host</b> always stays open. Websites are not affected. }
      . 'If Cloudflare does not send the name of a domain, it is closed as soon as any domain is blocked.'
      . "</p>\n";

    print '<div class="bar"><div class="chips" role="group" aria-label="Show domains">';
    print qq{<button type="button" class="chip" value="$_->[0]">$_->[1] <b></b></button>}
      for [ all => 'All' ], @port_modes;
    print '</div><input type="search" class="find" data-part="search" placeholder="Search domains"'
      . ' aria-label="Search domains" autocomplete="off"></div>'
      . qq{\n<p class="none" data-part="none" role="status" hidden>No domain matches your search.</p>\n};

    print '<form method="post" id="wab-access"><div class="bulk" data-part="bulk" hidden><b role="status"></b>'
      . '<label>Set <select data-part="port">'
      . '<option value="both">WHM and cPanel</option>'
      . '<option value="whm">WHM only</option>'
      . '<option value="cpanel">cPanel only</option>'
      . '</select> to</label>';
    print qq{<button type="button" data-mode="$_->[0]">$_->[1]</button>} for @port_modes;
    print '<button type="button" class="plain" data-part="clear">Clear selection</button></div>';

    print '<div class="list"><div class="row titles"><label class="pickall">'
      . '<input type="checkbox" data-part="everyone" aria-label="Select all shown domains">'
      . "<span>Main domain</span></label><div>$ports[0][1]</div><div>$ports[1][1]</div></div>";
    show_port_row( $_, $data->{'rules'} ) for @{ $data->{'domains'} };

    print '</div><div class="save" data-part="save"><span role="status">No unsaved changes</span>'
      . '<button type="button" data-part="undo" hidden>Undo changes</button>'
      . '<button class="main" name="do" value="save">Save</button></div></form>'
      . "\n";
}

sub show_port_row {
    my ( $domain, $rules ) = @_;
    my $name = esc($domain);

    print qq{<div class="row"><label class="name"><input type="checkbox" class="pick"><span>$name</span></label>};
    for my $port (@ports) {
        my ( $key, $title ) = @$port;
        my $current = $rules->{$domain}{$key} // 'allow';

        print qq{<fieldset><legend>$title</legend><div class="seg">};
        for my $choice (@port_modes) {
            my ( $mode, $label ) = @$choice;
            my $id      = "$key-$mode-$name";
            my $checked = $mode eq $current ? ' checked' : '';
            print qq{<input type="radio" id="$id" name="$key:$name" value="$mode"$checked}
              . qq{ aria-label="$name, $title: $label"><label for="$id">$label</label>};
        }
        print '</div></fieldset>';
    }
    print '</div>';
}

# ---- Security: Protection and Open ports

my $PROGRAMS = 'Required programs';

my %guard_action = (
    'scan'       => [ 'scan',           'The scan has started. It runs in the background.' ],
    'testmail'   => [ 'testmail',       'A test email is on its way.' ],
    'ports-keep' => [ 'ports-keep',     'The new ports are kept.' ],
    'ports-undo' => [ 'ports-now-undo', 'The earlier ports are back.' ],
    'ports-back' => ['ports-back'],
);

my %setting_pill = (
    on      => [ 'On',            '' ],
    off     => [ 'Off',           'off' ],
    part    => [ 'Partly on',     'new' ],
    old     => [ 'Older job',     'new' ],
    missing => [ 'Not installed', 'off' ],
    na      => [ 'Not needed',    'grey' ],
    error   => [ 'Not readable',  'new' ],
);

my %program_pill = (
    on      => [ 'Installed',     '' ],
    off     => [ 'Not running',   'off' ],
    missing => [ 'Not installed', 'off' ],
    na      => [ 'Not needed',    'grey' ],
);

my %step_result = (
    waiting => 'Waiting',
    running => 'Working',
    done    => 'Done',
    failed  => 'Failed',
);

sub load_guard {
    my ( $args, $input, $message ) = ( ['status'] );
    my $reload = 0;

    if ( $action =~ /^off:([a-z0-9]+)$/ ) {
        $args   = [ 'off', $1 ];
        $reload = 1;
    }
    elsif ( $action =~ /^on:([a-z0-9]+)$/ ) {
        $args   = ['setup'];
        $input  = setup_request($1);
        $reload = 1;
    }
    elsif ( $action =~ /^(all|programs)$/ ) {
        $args   = ['setup'];
        $input  = setup_request( split /,/, $form->{$action} // '' );
        $reload = 1;
    }
    elsif ( $action =~ /^(leave|want):([a-z0-9]+)$/ ) {
        $args   = [ $1, $2 ];
        $reload = 1;
    }
    elsif ( $action eq 'ports' ) {
        $args  = ['ports'];
        $input = Cpanel::JSON::Dump( { open => $form->{'open'} // '', cf => $form->{'cf'} ? 1 : 0 } );
    }
    elsif ( my $known = $guard_action{$action} ) {
        ( my $command, $message ) = @$known;
        $args = [$command];
    }

    ( my $data, $error ) = guard( $args, $input );
    if ( !$error ) {
        redirect("page=$page") if $reload;
        $success = $message;
    }
    return $data;
}

sub setup_request {
    my (@ids) = @_;
    my %values = map { /^v:(\w+)$/ ? ( $1 => $form->{$_} ) : () } keys %$form;
    return Cpanel::JSON::Dump( { ids => \@ids, values => \%values } );
}

sub items_in_use {
    return grep { $_->{'state'} ne 'na' && !$_->{'left'} } @_;
}

sub count_on {
    return scalar grep { $_->{'state'} eq 'on' } @_;
}

sub show_security {
    my ($data) = @_;
    my @programs = grep { $_->{'group'} eq $PROGRAMS } @{ $data->{'items'} };
    my @settings = grep { $_->{'group'} ne $PROGRAMS } @{ $data->{'items'} };
    my @needed   = grep { $_->{'state'} =~ /^(missing|off)$/ } @programs;
    my @used     = items_in_use(@settings);
    my @todo     = grep { $_->{'state'} !~ /^(on|error)$/ } @used;
    my $job      = $data->{'job'} // {};
    my $disabled = $job->{'running'} ? ' disabled' : '';

    my ( @groups, %in_group );
    for my $item (@settings) {
        my $group = $item->{'group'};
        push @groups, $group if !$in_group{$group};
        push @{ $in_group{$group} }, $item;
    }

    show_job($job);
    my %step_of = $job->{'running'} ? map { $_->{'id'} => $_ } @{ $job->{'steps'} } : ();

    # Enter in a text field presses the first button of the form, so the first one does nothing.
    print '<form method="post" action="index.cgi?page=security">'
      . '<button name="do" value="none" class="first" tabindex="-1" aria-hidden="true"></button>';
    print '<input type="hidden" name="programs" value="' . join( ',', map { $_->{'id'} } @needed ) . '">';
    print '<input type="hidden" name="all" value="' . join( ',', map { $_->{'id'} } @todo ) . '">';

    print '<div class="two start">';
    show_programs( \@programs, scalar @needed, $disabled );
    show_auto_setup( \@used, \@todo, $disabled );
    print '</div>';

    show_group_filter( \@used, \@groups, \%in_group );
    for my $group (@groups) {
        my $name = esc($group);
        print qq{<section class="grp" data-g="$name"><h3>$name</h3><div class="list">};
        show_setting( $_, $disabled, $step_of{ $_->{'id'} } ) for @{ $in_group{$group} };
        print '</div></section>';
    }

    print '</form>';
}

sub show_job {
    my ($job) = @_;
    my $running = $job->{'running'};
    return if !$job->{'steps'};
    return if !$running && !$job->{'stopped'} && time - $job->{'at'} >= 1800;

    my $title = 'Last change';
    if ($running) {
        $title = 'Working on it';
    }
    elsif ( $job->{'stopped'} ) {
        $title = 'The last change stopped before it finished';
    }

    my $refresh = $running ? ' data-run="1"' : '';
    print qq{<section class="card job"$refresh role="status"><h3>$title</h3><ul>};
    for my $step ( @{ $job->{'steps'} } ) {
        my $result = $step->{'result'};
        print '<li class="' . esc($result) . '"><div>' . esc( $step->{'name'} );
        print ', turn off' if $step->{'do'} eq 'off';
        print '<p>' . esc( $step->{'why'} ) . '</p>' if $step->{'why'};
        print '</div><span>' . ( $step_result{$result} // '' ) . '</span></li>';
    }
    print '</ul></section>';
}

sub show_programs {
    my ( $programs, $needed, $disabled ) = @_;
    my $summary = $needed ? pill( "$needed missing", 'off' ) : pill('Ready');

    print qq{<section class="card"><div class="line"><h3>Required programs</h3>$summary</div><ul class="prog">};
    for my $item (@$programs) {
        my ( $id, $state, $name ) = ( $item->{'id'}, $item->{'state'}, esc( $item->{'name'} ) );
        my $pill = pill( @{ $program_pill{$state} // [ 'Not readable', 'new' ] } );

        print "<li><div><b>$name</b><p>" . esc( $item->{'text'} ) . '</p>';
        print '<p class="now">' . esc( $item->{'detail'} ) . '</p>' if $item->{'detail'} && $state ne 'off';
        print qq{</div><div class="end">$pill};
        if ( $state =~ /^(missing|off)$/ ) {
            my $verb = $state eq 'off' ? 'Start' : 'Install';
            print qq{<button name="do" value="on:$id" data-name="$name" aria-label="$verb $name"$disabled>}
              . "$verb</button>";
        }
        print '</div></li>';
    }
    print '</ul>';
    if ($needed) {
        my @names    = map { $_->{'name'} } grep { $_->{'state'} =~ /^(missing|off)$/ } @$programs;
        my $question = esc( join "\n- ", 'Install:', @names ) . "\n\nThis can take a few minutes.";
        print qq{<button class="main" name="do" value="programs" data-ask="$question"$disabled>Install all ($needed)</button>};
    }
    print '</section>';
}

sub show_auto_setup {
    my ( $used, $todo, $disabled ) = @_;
    my $total   = @$used;
    my $left    = @$todo;
    my $on      = count_on(@$used);
    my $percent = $total ? int( 100 * $on / $total ) : 0;

    print qq{<section class="card"><h3>Auto setup</h3><div class="num">$on of $total on</div>}
      . qq{<div class="meter"><i style="width:$percent%"></i></div>};
    if ($left) {
        print '<p class="hint">Turns on these settings with one click.'
          . ' A program that is missing is installed first:</p><ul class="todo">';
        print '<li>' . esc( $_->{'name'} ) . '</li>' for @$todo;
        my $question = esc( join "\n- ", 'Turn on:', map { $_->{'name'} } @$todo );
        my @notes    = grep { $_ } map { $_->{'ask'} } @$todo;
        $question .= "\n\n" . esc( join "\n", @notes ) if @notes;
        print qq{</ul><button class="main" name="do" value="all" data-ask="$question"$disabled>Auto setup ($left)</button>}
          . '<p class="hint">To choose yourself, use the switches in the list below.</p>';
    }
    else {
        print '<p class="hint">Every setting in the list is on.</p>';
    }
    print '<p class="hint">Open ports are never changed by Auto setup, because you confirm them yourself.'
      . ' <a href="index.cgi?page=openports">Set them here</a>.</p></section>';
}

sub show_group_filter {
    my ( $used, $groups, $in_group ) = @_;

    print '<div class="chips cats" role="group" aria-label="Show a category">'
      . '<button type="button" class="chip" value="all" aria-pressed="true">All <b>'
      . count_on(@$used) . '/'
      . @$used
      . '</b></button>';
    for my $group (@$groups) {
        my @items = items_in_use( @{ $in_group->{$group} } );
        my $name  = esc($group);
        print qq{<button type="button" class="chip" value="$name" aria-pressed="false">$name <b>}
          . count_on(@items) . '/'
          . @items
          . '</b></button>';
    }
    print '</div>';
}

sub show_setting {
    my ( $item, $disabled, $step ) = @_;
    my ( $state, $name ) = ( $item->{'state'}, esc( $item->{'name'} ) );
    my $working = $step && $step->{'result'} =~ /^(waiting|running)$/;

    my $pill = '';
    if ($working) {
        $pill = pill( 'Working', 'busy' );
    }
    elsif ( $item->{'left'} ) {
        $pill = pill( 'Left out', 'grey' );
    }
    elsif ( $state !~ /^(on|off)$/ ) {
        $pill = pill( @{ $setting_pill{$state} } );
    }

    print qq{<div class="row item"><div class="what"><b>$name</b><p>} . esc( $item->{'text'} ) . '</p>';
    print '<p class="now">' . esc( $item->{'detail'} ) . '</p>' if $item->{'detail'};
    print qq{</div><div class="mark">$pill</div><div class="ctl">};
    show_setting_field( $item, $disabled ) if $item->{'field'} && $state ne 'na';
    show_setting_buttons( $item, $name, $disabled );
    show_setting_switch( $item, $name, $disabled, $working ) if $state !~ /^(na|error)$/;
    print '</div></div>';
}

sub show_setting_field {
    my ( $item, $disabled ) = @_;
    my $field = $item->{'field'};
    my $limit = $field->{'type'} eq 'number' ? ' min="1" max="999999"' : '';

    print '<label class="fld">'
      . esc( $field->{'label'} )
      . qq{ <input type="$field->{'type'}" name="v:$item->{'id'}" value="}
      . esc( $field->{'value'} )
      . qq{"$limit$disabled></label>};
}

sub show_setting_buttons {
    my ( $item, $name, $disabled ) = @_;
    my ( $id, $state ) = ( $item->{'id'}, $item->{'state'} );

    if ( $state eq 'on' ) {
        print qq{<button name="do" value="on:$id" aria-label="Save: $name"$disabled>Save</button>} if $item->{'field'};
        print qq{<button name="do" value="scan"$disabled>Scan now</button>}        if $id eq 'scan';
        print qq{<button name="do" value="testmail"$disabled>Send a test</button>} if $id eq 'alert';
        return;
    }
    return if $state =~ /^(na|error)$/;

    if ( $state eq 'part' && $item->{'can_off'} ) {
        print qq{<button class="plain" name="do" value="off:$id" data-ask="Turn off: $name?"}
          . qq{ aria-label="Turn off: $name"$disabled>Turn off</button>};
    }
    my ( $command, $label ) = $item->{'left'} ? ( 'want', 'Ask again' ) : ( 'leave', 'Leave out' );
    print qq{<button class="plain" name="do" value="$command:$id" aria-label="$label: $name"$disabled>$label</button>};
}

sub show_setting_switch {
    my ( $item, $name, $disabled, $working ) = @_;
    my ( $id, $on ) = ( $item->{'id'}, $item->{'state'} eq 'on' );
    if ( $on && !$item->{'can_off'} ) {
        print pill('On');
        return;
    }
    my $command  = $on ? "off:$id"          : "on:$id";
    my $question = $on ? "Turn off: $item->{'name'}?" : $item->{'ask'};
    print toggle( $command, $name, $working ? !$on : $on, ask => $question, off => $disabled );
}

sub show_openports {
    my ($data) = @_;
    my $ports    = $data->{'ports'};
    my $disabled = $data->{'job'}{'running'} ? ' disabled' : '';

    my $pill = pill( 'Not locked', 'off' );
    if ( !$ports->{'ready'} ) {
        $pill = pill( 'Firewall not ready', 'off' );
    }
    elsif ( $ports->{'locked'} ) {
        $pill = pill('Locked');
    }

    print qq{<section class="card ports"><div class="line"><h3>Open ports</h3>$pill</div>};
    if ( !$ports->{'ready'} ) {
        print '<p class="hint">firewalld is not running, or its default zone accepts everything.'
          . ' Install or start it on the Protection page.</p>';
    }
    elsif ( $ports->{'left'} ) {
        show_ports_trial( $ports->{'left'} );
    }
    else {
        show_ports_form( $ports, $disabled );
    }
    print '</section>';
}

sub show_ports_trial {
    my ($seconds) = @_;
    my $clock    = sprintf( '%d:%02d', int( $seconds / 60 ), $seconds % 60 );
    my $form_tag = '<form method="post" action="index.cgi?page=openports">';

    print '<p class="hint">The new ports are on trial. Open WHM and one of your sites in a new private window.'
      . ' If both work, keep them. Without an answer the earlier ports come back by themselves.</p>';
    print qq{<p class="count" data-left="$seconds" role="timer">$clock</p>};
    print qq{<div class="acts">$form_tag}
      . '<button class="main" name="do" value="ports-keep">Keep the new ports</button></form>'
      . $form_tag
      . '<button name="do" value="ports-undo">Bring the earlier ports back</button></form></div>';
}

sub show_ports_form {
    my ( $ports, $disabled ) = @_;
    my @ssh       = @{ $ports->{'ssh'} };
    my @open      = $ports->{'locked'} ? @{ $ports->{'open'} } : ( @ssh, 25, 2083, 2087 );
    my $open_list = esc( join ', ', grep { !/^(80|443)$/ } @open );

    print '<p class="hint">Everything that is not in this list is closed to the outside. SSH ('
      . esc( join ', ', @ssh )
      . ') always stays open. If this server answers DNS for your domains, add 53.'
      . ' If people use mail apps, add 465, 587, 993 and 995.</p>';
    if ( @{ $ports->{'services'} } ) {
        print '<p class="hint">Services open now: ' . esc( join ', ', @{ $ports->{'services'} } ) . '.</p>';
    }
    if ( my $extra = @{ $ports->{'extra'} } ) {
        print qq{<p class="hint">$extra other accept rules were added by hand. They stay.</p>};
    }

    my $ssh_list  = esc( join ',', @ssh );
    my $listening = esc( join ';', map { "$_->{'port'}=$_->{'name'}" } @{ $ports->{'listening'} } );
    print '<form method="post" action="index.cgi?page=openports" id="wab-ports"'
      . qq{ data-ssh="$ssh_list" data-listen="$listening">};
    print '<label class="fld wide">Open to everyone '
      . qq{<input type="text" name="open" value="$open_list" autocomplete="off" spellcheck="false"></label>\n};

    my $checked      = $ports->{'cf'} ? ' checked' : '';
    my $cf_disabled  = ' disabled';
    my $cf_condition = 'Turn on Real visitor addresses first.';
    if ( $ports->{'realip'} ) {
        $cf_disabled  = '';
        $cf_condition = 'A site that is not behind Cloudflare closes.'
          . ' The daily address list update is turned on too.';
    }
    print qq{<label class="chk"><input type="checkbox" name="cf" value="1"$checked$cf_disabled>}
      . "<span><b>Ports 80 and 443 for Cloudflare only</b>$cf_condition</span></label>\n";

    print '<p class="now" role="status"></p><div class="acts">'
      . '<button class="main" name="do" value="ports" data-ask="The new ports are tried for 5 minutes.'
      . qq{ If you do not confirm them, the earlier ones come back."$disabled>Try these ports</button></form>};
    if ( $ports->{'undo'} ) {
        print '<form method="post" action="index.cgi?page=openports">'
          . '<button name="do" value="ports-back">Go back to the earlier list</button></form>';
    }
    print '</div>';
}

# ---- Access: HTTPS redirect

sub load_https {
    ( my $data, $error ) = tasks( ['status'] );
    return $data if !$data || $action ne 'save';

    my @off     = grep { !$form->{"go:$_"} } @{ $data->{'domains'} };
    my $request = Cpanel::JSON::Dump( { on => $form->{'on'} ? 1 : 0, off => \@off } );
    ( $data, $error ) = tasks( ['https'], $request );
    return $data if !$data || $error;

    $success =
      $data->{'https'}{'on'}
      ? 'Saved. Port 80 now redirects to https.'
      : 'Saved. Port 80 opens sites without a redirect.';

    my @warnings;
    if ( my @left = @{ $data->{'left'} // [] } ) {
        push @warnings,
            'Left off: '
          . join( ', ', @left )
          . '. Cloudflare sends its visitors to port 80, so a redirect would loop and close the site.'
          . ' Set its SSL mode to Full (strict) in Cloudflare, then turn it on here.';
    }
    if ( my @unsure = @{ $data->{'unsure'} // [] } ) {
        push @warnings,
          'Turned on, but not tested: ' . join( ', ', @unsure ) . '. Open each one to make sure it works.';
    }
    $warning = join ' ', @warnings;
    return $data;
}

sub show_https {
    my ($data) = @_;
    my %is_off  = map { $_ => 1 } @{ $data->{'https'}{'off'} };
    my $checked = $data->{'https'}{'on'} ? ' checked' : '';

    print '<form method="post" class="tracked"><section class="card line"><div><h3>Redirect port 80 to https</h3>'
      . '<p class="hint">Port 80 stays open, but only sends visitors to the same address on https.'
      . ' Certificate checks still work.</p></div>'
      . qq{<label class="sw"><input type="checkbox" name="on" value="1"$checked}
      . ' aria-label="Redirect port 80 to https"><i></i></label></section>'
      . "\n";
    print '<p class="hint">Each choice also covers the subdomains. New domains are redirected too.'
      . ' A domain whose Cloudflare SSL mode is Flexible would loop, so it is tested when you save'
      . ' and left off if needed. If you change a domain back to Flexible later, turn it off here first.</p>'
      . "\n";

    print '<div class="list">';
    for my $domain ( @{ $data->{'domains'} } ) {
        my $name = esc($domain);
        my $on   = $is_off{$domain} ? '' : ' checked';
        print qq{<div class="row two-col"><span class="name">$name</span><label class="sw">}
          . qq{<input type="checkbox" name="go:$name" value="1"$on aria-label="Redirect $name to https">}
          . '<i></i></label></div>';
    }
    print '</div><div class="save"><span role="status">Saving can take up to a minute</span>'
      . '<button class="main" name="do" value="save">Save</button></div></form>';
}

# ---- Cloudflare

sub load_cloudflare {
    my ( $args, $message ) = ( ['status'] );
    if ( $action =~ /^(cfips|tunnel)-(on|off)$/ ) {
        $args    = [ 'switch', $1, $2 ];
        $message = 'Saved.';
    }
    elsif ( $action eq 'cfips' ) {
        $args    = ['cfips'];
        $message = 'The list was checked.';
    }
    elsif ( $action eq 'restart' ) {
        $args    = [ 'restart', $form->{'id'} // '' ];
        $message = 'The tunnel is running again.';
    }

    ( my $data, $error ) = tasks($args);
    $success = $message if !$error;
    return $data;
}

sub action_form {
    my ( $command, $text, $class ) = @_;
    return qq{<form method="post"><button class="$class" name="do" value="$command">$text</button></form>};
}

sub show_cloudflare {
    my ($data) = @_;
    print '<div class="two">';
    show_address_list( $data->{'cfips'} );
    show_tunnels( $data->{'tunnel'}, $data->{'contact'} );
    print '</div>';
    show_events( $data->{'events'} );
}

sub show_address_list {
    my ($list) = @_;
    my $switch = '';
    if ( $list->{'ready'} ) {
        my $command = $list->{'on'} ? 'cfips-off' : 'cfips-on';
        $switch = '<form method="post">' . toggle( $command, 'Update the list daily', $list->{'on'} ) . '</form>';
    }

    print qq{<section class="card"><div class="line"><h3>Daily address list</h3>$switch</div>};
    if ( !$list->{'ready'} ) {
        print '<p class="hint">This server has no firewall sets named cloudflare4 and cloudflare6,'
          . ' so there is no list to update.</p></section>';
        return;
    }

    my $access = $list->{'guarded'} ? 'Open to Cloudflare only' : 'Not limited to Cloudflare';
    print '<p class="hint">Once a day at 04:20 the official Cloudflare list is read and used for ports 80 and 443.'
      . ' A list that looks wrong is not used.</p>';
    print qq{<dl class="facts"><div><dt>Ports 80 and 443</dt><dd>$access</dd></div>}
      . "<div><dt>Ranges in use</dt><dd>$list->{'v4'} IPv4, $list->{'v6'} IPv6</dd></div>"
      . '<div><dt>Last check</dt><dd>'
      . last_check( $list->{'last'} )
      . '</dd></div></dl>';

    print '<div class="acts">'
      . action_form( 'cfips', 'Check now', '' )
      . '</div><p class="hint">Stopping the daily update does not open the ports.</p></section>';
}

sub last_check {
    my ($last) = @_;
    return 'Not checked yet' if !$last;

    my ( undef, $minute, $hour, $day, $month, $year ) = localtime $last->{'at'};
    my $month_name = (qw(Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec))[$month];
    my $when       = sprintf( '%d %s %d, %02d:%02d. ', $day, $month_name, $year + 1900, $hour, $minute );
    return $when . esc( $last->{'text'} );
}

sub show_tunnels {
    my ( $tunnel, $contact ) = @_;
    my $command = $tunnel->{'on'} ? 'tunnel-off' : 'tunnel-on';
    my $switch  = '<form method="post">' . toggle( $command, 'Watch the tunnels', $tunnel->{'on'} ) . '</form>';
    my $address = esc( $contact || 'the WHM contact address, which is not set' );

    print qq{<section class="card"><div class="line"><h3>Watch the tunnels</h3>$switch</div>}
      . '<p class="hint">Every 10 minutes each tunnel is checked. One that is down is started.'
      . " If it does not come back, an email goes to $address.</p>";
    print '<p class="hint">No Cloudflare Tunnel was found on this server.</p>' if !@{ $tunnel->{'items'} };

    print '<ul class="tun">';
    show_tunnel($_) for @{ $tunnel->{'items'} };
    print '</ul></section>';
}

sub show_tunnel {
    my ($item) = @_;
    my ( $id, $name ) = ( esc( $item->{'id'} ), esc( $item->{'name'} ) );
    my $pill  = $item->{'up'} ? pill('Connected') : pill( 'Down', 'off' );
    my $names = esc( join( ', ', @{ $item->{'names'} } ) || 'No names added' );
    my $question =
        'Restart this tunnel? Everything opened through it stops for a few seconds,'
      . ' WHM too if you use it that way.';

    print "<li><div><b>$name</b><p>" . esc( $item->{'where'} ) . qq{</p><p>$names</p></div><div class="end">$pill};
    print qq{<form method="post"><input type="hidden" name="id" value="$id">}
      . qq{<button name="do" value="restart" aria-label="Restart $name" data-ask="$question">}
      . 'Restart</button></form></div></li>';
}

sub show_events {
    my ($events) = @_;

    print '<section class="card events"><h3>Recent activity</h3>';
    if (@$events) {
        print '<ul>';
        for my $event (@$events) {
            my ( $date, $text ) = $event =~ /^(\S+ \S+) (.*)$/;
            print '<li><span>' . esc($date) . '</span>' . esc($text) . '</li>';
        }
        print '</ul>';
    }
    else {
        print '<p class="hint">Nothing yet.</p>';
    }
    print '</section>';
}

# ---- Settings: About and updates

my @features = (
    [ 'Shows what needs attention', 'Load, sites, certificates, mail, backups and errors, with alerts by email or Telegram.' ],
    [ 'Protects the server',        'Malware scan, sign-in rules, updates, firewall, and who can open WHM and cPanel.' ],
    [ 'Makes it faster',            'Three profiles and own numbers for Apache, PHP and the database.' ],
    [ 'Installs programs',          'Only what fits this server, with PHP versions and a cache for single accounts.' ],
    [ 'Finds the cause',            'Why a site is down, why the server is slow, and what each error means.' ],
    [ 'Lets you go back',           'Changes are checked, and most can be undone in the history.' ],
);

my %about_message = (
    update => 'Updated.',
    back   => 'The earlier version is back.',
);

sub load_about {
    if ( $action eq 'update' || $action eq 'back' ) {
        my @args = $action eq 'update' ? ( 'update', $form->{'commit'} // '' ) : ('back');
        ( undef, $error ) = updater(@args);

        # This file itself was replaced, so the new one has to show the page.
        redirect("page=about&done=$action") if !$error;
    }

    my ( $data, $problem ) = updater( 'check', $action eq 'check' ? 'fresh' : () );
    $error ||= $problem;
    $success = $about_message{ $form->{'done'} // '' } if !$is_post;
    return $data;
}

sub show_about {
    my ($data) = @_;
    my $version = esc( $data ? $data->{'installed'} : installed_version() );

    show_author();
    print '<div class="two"><section class="card"><h3>Version</h3>'
      . qq{<div class="num">$version }
      . update_pill($data)
      . '</div>';
    if ( $data && $data->{'available'} ) {
        show_new_version($data);
    }
    elsif ( $data && $data->{'same_number'} ) {
        print '<p class="hint">GitHub has changed files, but the number in plugin/VERSION is still '
          . "$version. Raise it there to offer the update.</p>";
    }

    print '<div class="acts">';
    if ( $data && $data->{'available'} ) {
        print '<form method="post"><input type="hidden" name="commit" value="'
          . esc( $data->{'commit'} )
          . '"><button class="main" name="do" value="update">Update</button></form>';
    }
    print '<form method="post"><button name="do" value="check">Check for updates</button></form>';
    if ( $data && $data->{'can_go_back'} ) {
        print '<form method="post">'
          . '<button name="do" value="back">Go back to the earlier version</button></form>';
    }
    print '</div><p class="hint">Your choices stay as they are when you update.</p></section>' . "\n";

    print '<section class="card"><h3>What WeAreBoss does</h3><ul class="does">';
    print "<li><b>$_->[0]</b>$_->[1]</li>" for @features;
    print '</ul></section></div>';
}

sub show_author {
    my $image = MIME::Base64::encode_base64( slurp('avatar.img'), '' );
    my $type  = $image =~ /^iVBOR/ ? 'png' : 'jpeg';

    print qq{<section class="card me"><img src="data:image/$type;base64,$image" alt="Photo of $author{'name'}">}
      . "<div><p>Created by</p><h3>$author{'name'}</h3></div>"
      . qq{<a class="btn-link" href="$author{'github'}" target="_blank" rel="noopener noreferrer">}
      . "github.com/$author{'user'}</a></section>\n";
}

sub update_pill {
    my ($data) = @_;
    return '' if $error || !$data;
    return pill( 'Update ready', 'new' ) if $data->{'available'};
    return '' if $data->{'same_number'};
    return pill('Latest version');
}

sub show_new_version {
    my ($data) = @_;

    print '<div class="new-ver"><h4>What is new in ' . esc( $data->{'version'} ) . '</h4><ul>';
    print '<li><span>' . esc( $_->{'date'} ) . '</span>' . esc( $_->{'text'} ) . '</li>' for @{ $data->{'changes'} };
    print '</ul><details><summary>Files that change</summary><p>'
      . esc( join ', ', @{ $data->{'files'} } )
      . '</p></details></div>';
}

# ---- Dispatch

my ( $load, $show ) = @{ $view{$page} // [ \&load_python_page, \&show_python_page ] };
my $data = $load->();

my $tab  = $data && $data->{'tab'} || $form->{'tab'} || '';
my $here = $section_of{"$page:$tab"};
if ( !$here ) {
    $tab  = $first_tab{$page} // '';
    $here = $section_of{"$page:$tab"};
}

# An open page loads itself again when an update has changed the scripts
my $build = join '.', map { ( stat "$HOME/$_" )[9] // 0 } qw(app.js style.css);

print "Content-type: text/html; charset=utf-8\r\n\r\n";
if ( !$is_part ) {
    Whostmgr::HTMLInterface::defheader( 'WeAreBoss', '', '/cgi/weareboss/index.cgi' );
    print '<style>' . slurp('style.css') . qq{</style><div class="wab" data-build="$build">};
    print '<button type="button" class="menu-btn" aria-expanded="false" aria-controls="wab-menu">Menu</button>';
}
show_menu($here);
print qq{<main id="wab-main" data-view="$page:$tab" data-build="$build">};
show_head( $here, $tab );
show_notes();
$show->($data) if $data || $page eq 'about';
print '</main>';
if ( !$is_part ) {
    print '</div><script>' . slurp('app.js') . '</script>';
    Whostmgr::HTMLInterface::deffooter();
}
