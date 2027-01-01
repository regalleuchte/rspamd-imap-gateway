# SPDX-License-Identifier: AGPL-3.0-only
FROM alpine:3.23@sha256:469c9ea410b9215eaee7976ba6c0639039b444be8e5d638f7abbada189971eb2
# Any 1.25 release, because Alpine removes older builds after a security fix.
RUN apk add --no-cache "unbound~1.25"
COPY common.conf forward.conf recursive.conf /etc/unbound/
RUN unbound-checkconf /etc/unbound/forward.conf && unbound-checkconf /etc/unbound/recursive.conf
USER unbound
ENTRYPOINT ["unbound", "-d", "-c"]
CMD ["/etc/unbound/forward.conf"]
