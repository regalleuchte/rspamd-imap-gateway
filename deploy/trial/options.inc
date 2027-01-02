history_rows = 0;
# There is no DNS here. Only the points from Bayes are used.
dns {
    nameserver = ["127.0.0.1:9"];
    timeout = 0.1s;
    retransmits = 1;
}
