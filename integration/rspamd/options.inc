# Dead resolver on purpose: scores stay reproducible and nothing leaves the host.
dns { nameserver = ["127.0.0.1:9"]; timeout = 0.1s; retransmits = 1; }
