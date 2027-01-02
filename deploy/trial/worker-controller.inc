# Accepts training. Reachable only for the container that runs the trial, so
# the password is no secret. Same value in compose.yml.
bind_socket = "*:11334";
password = "trial";
enable_password = "trial";
