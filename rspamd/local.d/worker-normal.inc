bind_socket = "*:11333";
# By default a request can name a file, which Rspamd then reads and scores in
# place of the message. The service always sends the message itself.
allow_file_and_shm_inputs = false;
