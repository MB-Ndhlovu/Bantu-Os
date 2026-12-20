/*
 * bantu_os/init/tests/test_ipc.c
 * Unit tests for the init IPC layer: FIFO permissions and message round-trip.
 */

#define _POSIX_C_SOURCE 200809L
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#include "../ipc/ipc.h"
#include "../core/errors.h"

static void fifo_path(char *buf, size_t bufsiz, int32_t pid, char type)
{
    snprintf(buf, bufsiz, "/tmp/bantu_ipc_%d_%c", pid, type);
}

static void cleanup_fifos(int32_t pid)
{
    char path[128];
    fifo_path(path, sizeof(path), pid, 'r');
    unlink(path);
    fifo_path(path, sizeof(path), pid, 'w');
    unlink(path);
}

void test_fifo_permissions(void)
{
    printf("[test] test_fifo_permissions...\n");
    int32_t pid = (int32_t)getpid();
    cleanup_fifos(pid);

    ipc_endpoint_t ep = {0};
    assert(ipc_endpoint_create(pid, &ep) == BANTU_OK);

    char path[128];
    struct stat st;
    int found = 0;

    /* The endpoint creates the FIFO(s) it uses; every one must be 0600. */
    for (int i = 0; i < 2; i++) {
        fifo_path(path, sizeof(path), pid, i == 0 ? 'r' : 'w');
        if (stat(path, &st) != 0)
            continue;
        found++;
        assert(S_ISFIFO(st.st_mode));
        assert((st.st_mode & 0777) == 0600);
        assert((st.st_mode & 0077) == 0);
    }
    assert(found == 2);

    ipc_endpoint_destroy(&ep);
    cleanup_fifos(pid);
    printf("[test] PASS\n");
}

/* Regression: read and write FIFOs must be two distinct paths (the path helper
 * once collapsed both to the 'w' path, so only one FIFO was ever created). */
void test_distinct_read_write_fifos(void)
{
    printf("[test] test_distinct_read_write_fifos...\n");
    int32_t pid = (int32_t)getpid();
    cleanup_fifos(pid);

    ipc_endpoint_t ep = {0};
    assert(ipc_endpoint_create(pid, &ep) == BANTU_OK);

    char rpath[128], wpath[128];
    fifo_path(rpath, sizeof(rpath), pid, 'r');
    fifo_path(wpath, sizeof(wpath), pid, 'w');
    assert(strcmp(rpath, wpath) != 0);

    struct stat rst, wst;
    assert(stat(rpath, &rst) == 0);
    assert(stat(wpath, &wst) == 0);
    assert(S_ISFIFO(rst.st_mode));
    assert(S_ISFIFO(wst.st_mode));
    assert(rst.st_ino != wst.st_ino);
    assert((rst.st_mode & 0777) == 0600);
    assert((wst.st_mode & 0777) == 0600);

    /* The endpoint's read fd reads the read FIFO, and a send lands on it. */
    assert(ep.channels != NULL && ep.channels->read_fd >= 0);
    assert(ep.channels != NULL && ep.channels->write_fd >= 0);

    ipc_message_t msg = {0};
    msg.magic = IPC_MAGIC;
    msg.type = IPC_MSG_NOTIFY;
    msg.sender_pid = 12345;
    msg.receiver_pid = pid;
    assert(ipc_send(&ep, pid, &msg) == BANTU_OK);

    ipc_message_t got = {0};
    assert(ipc_recv(&ep, &got, 1000) == BANTU_OK);
    assert(got.receiver_pid == pid);
    assert(got.type == IPC_MSG_NOTIFY);

    ipc_endpoint_destroy(&ep);
    cleanup_fifos(pid);
    printf("[test] PASS\n");
}

void test_message_roundtrip(void)
{
    printf("[test] test_message_roundtrip...\n");
    int32_t pid = (int32_t)getpid();
    cleanup_fifos(pid);

    ipc_endpoint_t ep = {0};
    assert(ipc_endpoint_create(pid, &ep) == BANTU_OK);

    ipc_message_t msg = {0};
    msg.magic = IPC_MAGIC;
    msg.type = IPC_MSG_REQUEST;
    msg.sender_pid = 12345;
    msg.receiver_pid = pid;
    const char *payload = "ping";
    msg.payload_len = (uint16_t)strlen(payload);
    memcpy(msg.data, payload, msg.payload_len);
    ipc_set_priority(&msg, IPC_PRIO_HIGH);
    assert(msg.priority == IPC_PRIO_HIGH);

    assert(ipc_send(&ep, pid, &msg) == BANTU_OK);

    ipc_message_t got = {0};
    assert(ipc_recv(&ep, &got, 1000) == BANTU_OK);

    assert(got.magic == IPC_MAGIC);
    assert(got.type == IPC_MSG_REQUEST);
    assert(got.priority == IPC_PRIO_HIGH);
    assert(got.sender_pid == 12345);
    assert(got.receiver_pid == pid);
    assert(got.payload_len == msg.payload_len);
    assert(memcmp(got.data, payload, msg.payload_len) == 0);

    ipc_endpoint_destroy(&ep);
    cleanup_fifos(pid);
    printf("[test] PASS\n");
}

int main(void)
{
    printf("=== Bantu-OS IPC tests ===\n");

    test_fifo_permissions();
    test_distinct_read_write_fifos();
    test_message_roundtrip();

    printf("\n=== ALL TESTS PASSED ===\n");
    return 0;
}
