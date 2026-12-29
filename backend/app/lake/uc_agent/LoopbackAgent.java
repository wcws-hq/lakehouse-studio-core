// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import java.lang.instrument.Instrumentation;

import io.vertx.core.net.SocketAddress;

import net.bytebuddy.agent.builder.AgentBuilder;
import net.bytebuddy.asm.Advice;
import net.bytebuddy.matcher.ElementMatchers;

/**
 * Java agent for the managed Unity Catalog server. UC 0.7 serves its REST API on the Armeria server bound to `127.0.0.1:<port+1>`,
 * but publishes it through a Vert.x "URL transcoder" on `<port>` that listens on every network interface and has no bind-address
 * option. Every Vert.x HTTP server listen call funnels through `HttpServerImpl.listen(SocketAddress)`; this agent rewrites a wildcard
 * host there to the loopback address. Loaded with `-javaagent:` and run on UC's own classpath (Vert.x and ByteBuddy are on it).
 */
public final class LoopbackAgent {
    private LoopbackAgent() {}

    public static void premain(String args, Instrumentation inst) {
        new AgentBuilder.Default()
            .disableClassFormatChanges()
            .with(AgentBuilder.RedefinitionStrategy.RETRANSFORMATION)
            .type(ElementMatchers.named("io.vertx.core.http.impl.HttpServerImpl"))
            .transform((builder, type, loader, module, domain) -> builder.visit(
                Advice.to(Rebind.class).on(ElementMatchers.named("listen").and(ElementMatchers.takesArguments(SocketAddress.class)))))
            .installOn(inst);
        System.err.println("LOOPBACK-AGENT installed");
    }

    public static final class Rebind {
        private Rebind() {}

        @Advice.OnMethodEnter
        static void enter(@Advice.Argument(value = 0, readOnly = false) SocketAddress address) {
            if (address != null && address.isInetSocket() && (address.host() == null || address.host().isEmpty()
                    || address.host().equals("0.0.0.0") || address.host().equals("::") || address.host().equals("0:0:0:0:0:0:0:0"))) {
                System.err.println("LOOPBACK-AGENT rebinding port " + address.port() + " to 127.0.0.1");
                address = SocketAddress.inetSocketAddress(address.port(), "127.0.0.1");
            }
        }
    }
}
