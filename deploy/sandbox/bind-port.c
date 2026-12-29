// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

// Statically linked so the app's dynamic loader only runs after the restriction.
#include <linux/landlock.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/prctl.h>
#include <sys/syscall.h>
#include <unistd.h>

int main(int argc, char **argv) {
    if (argc < 3) return 2;
    char *end;
    long port = strtol(argv[1], &end, 10);
    if (end == argv[1] || *end || port < 0 || port > 65535) return 2;

    const struct landlock_ruleset_attr rules = {.handled_access_net = LANDLOCK_ACCESS_NET_BIND_TCP};
    int fd = syscall(SYS_landlock_create_ruleset, &rules, sizeof rules, 0);
    if (fd < 0) goto error;
    // No supplied listen port means no TCP bind permission, not an ephemeral port grant.
    if (port) {
        const struct landlock_net_port_attr allow = {.allowed_access = LANDLOCK_ACCESS_NET_BIND_TCP, .port = port};
        if (syscall(SYS_landlock_add_rule, fd, LANDLOCK_RULE_NET_PORT, &allow, 0) < 0) goto error;
    }
    if (prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) < 0 || syscall(SYS_landlock_restrict_self, fd, 0) < 0) goto error;
    close(fd);
    execv(argv[2], argv + 2);
error:
    perror("Hosted app TCP port policy");
    return 1;
}
