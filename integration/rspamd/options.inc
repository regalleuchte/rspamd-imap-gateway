dns {
  # Dead resolver on purpose: scores stay reproducible and nothing leaves the host.
  nameserver = ["127.0.0.1:9"]; timeout = 0.1s; retransmits = 1;
  # Sender domains for the authentication tests. signed.example matches signed.eml,
  # whose private key was discarded.
  fake_records = [
    # A sending server with an SPF record, one of them on a blocklist.
    { name = "signed.example"; type = "txt"; replies = ["v=spf1 ip4:198.51.100.7 ip4:198.51.100.8 -all"]; },
    { name = "8.100.51.198.zen.spamhaus.org"; type = "a"; replies = ["127.0.0.4"]; },
    { name = "_dmarc.strict.example"; type = "txt"; replies = ["v=DMARC1; p=reject"]; },
    { name = "_dmarc.signed.example"; type = "txt"; replies = ["v=DMARC1; p=reject"]; },
    { name = "test._domainkey.signed.example"; type = "txt"; replies = ["v=DKIM1; k=rsa; p=MIGfMA0GCSqGSIb3DQEBAQUAA4GNADCBiQKBgQCoac8oXhLFKIrk/tPsNTARYDZF3qwBDGilU83CIRrq+8YKCt6R5qrn3ySbWX9elS5p811MohKg9bTdmX4UWu2x9JFSIPMbee+otblwxEshrCdBrCUb0dIvvkMqXsPjPOeTR00AN1q0a98zd4IRASrSw66FdrnucPrbTupzGFujRQIDAQAB"]; },
  ];
}
