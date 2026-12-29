# Use the in-stack Unbound for recursive DNS so DNSBL lookups are not
# rate-limited by a shared resolver. Critical for Spamhaus to work.
dns {
    nameserver = ["spamfilter-unbound"];
    timeout = 1s;
    sockets = 16;
    retransmits = 5;
}

# The gateway knows no client address. Rspamd would take the one from the top
# Received header instead, which can be a server inside the provider, and
# apply SPF and address blocklists to it. The headers themselves are still checked.
ignore_received = true;
