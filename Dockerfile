FROM ubuntu:24.04
COPY build/matrix_multiply /usr/local/bin/matrix_multiply
ENTRYPOINT ["/usr/local/bin/matrix_multiply"]
