# bantu_os/init/tests/Makefile

CC = gcc
CFLAGS = -Wall -Wextra -Werror -std=c11 -I.. -g
LDFLAGS =

TESTS = test_services test_ipc

all: $(TESTS)

test_services: test_services.c ../services.c ../services.h
	$(CC) $(CFLAGS) -o $@ test_services.c ../services.c $(LDFLAGS)

test_ipc: test_ipc.c ../ipc/ipc.c ../ipc/ipc.h
	$(CC) $(CFLAGS) -o $@ test_ipc.c ../ipc/ipc.c $(LDFLAGS)

clean:
	rm -f $(TESTS)

.PHONY: all clean
