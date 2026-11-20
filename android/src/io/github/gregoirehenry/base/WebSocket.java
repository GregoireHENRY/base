package io.github.gregoirehenry.base;

import android.util.Base64;

import java.io.BufferedInputStream;
import java.io.BufferedOutputStream;
import java.io.ByteArrayOutputStream;
import java.io.Closeable;
import java.io.EOFException;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.net.Socket;
import java.net.URI;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.SecureRandom;
import java.util.Collections;
import java.util.Locale;
import java.util.Map;

import javax.net.ssl.HttpsURLConnection;
import javax.net.ssl.SNIHostName;
import javax.net.ssl.SSLParameters;
import javax.net.ssl.SSLPeerUnverifiedException;
import javax.net.ssl.SSLSocket;
import javax.net.ssl.SSLSocketFactory;

/** A WebSocket client (RFC 6455), just what the node's connection to the hub needs: text messages both ways, the
 *  hub's pings answered, a message of up to MAX bytes. Android has no client of its own, and the app takes no
 *  library: nothing to download to build it. A message is sent whole under a lock, as the Python node does. */
final class WebSocket implements Closeable {
    static final int MAX = 96 * 1024 * 1024; // the hub's own limit (MSG_MAX)
    private static final String GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11";
    private static final SecureRandom RANDOM = new SecureRandom();

    /** The hub's answer to the handshake, when not a WebSocket: 401 for a token it refuses. */
    static final class Refused extends IOException {
        final int status;

        Refused(int status, String line) {
            super("the hub answered " + line);
            this.status = status;
        }
    }

    private final Socket socket;
    private final InputStream in;
    private final OutputStream out;
    private final Object sending = new Object();

    private WebSocket(Socket socket) throws IOException {
        this.socket = socket;
        this.in = new BufferedInputStream(socket.getInputStream(), 64 * 1024);
        this.out = new BufferedOutputStream(socket.getOutputStream(), 64 * 1024);
    }

    /** Connected, or an exception. readTimeout: the longest silence before the connection counts as dead (the hub
     *  pings every 30 s). */
    static WebSocket connect(String url, Map<String, String> headers, int connectTimeout, int readTimeout)
            throws IOException {
        URI u = URI.create(url);
        boolean tls = "wss".equalsIgnoreCase(u.getScheme());
        String host = u.getHost();
        int port = u.getPort() > 0 ? u.getPort() : (tls ? 443 : 80);
        Socket raw = new Socket();
        raw.connect(new InetSocketAddress(host, port), connectTimeout);
        Socket s = raw;
        if (tls) {
            SSLSocket ss = (SSLSocket) ((SSLSocketFactory) SSLSocketFactory.getDefault()).createSocket(raw, host, port, true);
            SSLParameters p = ss.getSSLParameters();
            p.setServerNames(Collections.singletonList(new SNIHostName(host))); // Cloudflare picks the site by it
            ss.setSSLParameters(p);
            ss.setSoTimeout(connectTimeout);
            ss.startHandshake();
            // a socket checks the certificate's chain, not that it names this host: as HTTPS does
            if (!HttpsURLConnection.getDefaultHostnameVerifier().verify(host, ss.getSession())) {
                ss.close();
                throw new SSLPeerUnverifiedException("the certificate is not " + host + "'s");
            }
            s = ss;
        }
        s.setSoTimeout(connectTimeout);
        WebSocket ws = new WebSocket(s);
        try {
            ws.handshake(u, host, port, tls, headers);
        } catch (IOException e) {
            ws.close();
            throw e;
        }
        s.setSoTimeout(readTimeout);
        return ws;
    }

    private void handshake(URI u, String host, int port, boolean tls, Map<String, String> headers) throws IOException {
        byte[] nonce = new byte[16];
        RANDOM.nextBytes(nonce);
        String key = Base64.encodeToString(nonce, Base64.NO_WRAP);
        String path = (u.getRawPath() == null || u.getRawPath().isEmpty() ? "/" : u.getRawPath())
                + (u.getRawQuery() != null ? "?" + u.getRawQuery() : "");
        boolean usual = port == (tls ? 443 : 80);
        StringBuilder r = new StringBuilder();
        r.append("GET ").append(path).append(" HTTP/1.1\r\n")
                .append("Host: ").append(host).append(usual ? "" : ":" + port).append("\r\n")
                .append("Upgrade: websocket\r\nConnection: Upgrade\r\n")
                .append("Sec-WebSocket-Key: ").append(key).append("\r\n")
                .append("Sec-WebSocket-Version: 13\r\n");
        for (Map.Entry<String, String> h : headers.entrySet()) {
            r.append(h.getKey()).append(": ").append(h.getValue()).append("\r\n");
        }
        r.append("\r\n");
        out.write(r.toString().getBytes(StandardCharsets.UTF_8));
        out.flush();
        String status = line();
        String[] parts = status.split(" ", 3);
        int code = parts.length > 1 ? parseInt(parts[1]) : 0;
        String accept = null;
        for (String h = line(); !h.isEmpty(); h = line()) {
            int colon = h.indexOf(':');
            if (colon > 0 && h.substring(0, colon).trim().equalsIgnoreCase("sec-websocket-accept")) {
                accept = h.substring(colon + 1).trim();
            }
        }
        if (code != 101) throw new Refused(code, status);
        String want;
        try {
            byte[] sha = MessageDigest.getInstance("SHA-1").digest((key + GUID).getBytes(StandardCharsets.US_ASCII));
            want = Base64.encodeToString(sha, Base64.NO_WRAP);
        } catch (java.security.NoSuchAlgorithmException e) {
            throw new IOException(e);
        }
        if (!want.equals(accept)) throw new IOException("not a WebSocket answer (Sec-WebSocket-Accept)");
    }

    private static int parseInt(String s) {
        try {
            return Integer.parseInt(s.trim());
        } catch (NumberFormatException e) {
            return 0;
        }
    }

    /** A header line, without its CRLF. */
    private String line() throws IOException {
        ByteArrayOutputStream b = new ByteArrayOutputStream();
        while (true) {
            int c = in.read();
            if (c < 0) throw new EOFException("the hub closed the connection");
            if (c == '\n') break;
            if (c != '\r') b.write(c);
            if (b.size() > 16 * 1024) throw new IOException("a header too long");
        }
        return b.toString("UTF-8");
    }

    /** The next text message; null when the hub closes the connection. Pings are answered on the way. */
    String receive() throws IOException {
        ByteArrayOutputStream message = null;
        while (true) {
            int b0 = read(), b1 = read();
            boolean fin = (b0 & 0x80) != 0;
            int opcode = b0 & 0x0f;
            boolean masked = (b1 & 0x80) != 0;
            long len = b1 & 0x7f;
            if (len == 126) {
                len = ((long) read() << 8) | read();
            } else if (len == 127) {
                len = 0;
                for (int i = 0; i < 8; i++) len = (len << 8) | read();
            }
            if (len < 0 || len > MAX) throw new IOException("a message larger than " + MAX + " bytes");
            byte[] mask = null;
            if (masked) {
                mask = new byte[4];
                readFully(mask);
            }
            byte[] payload = new byte[(int) len];
            readFully(payload);
            if (mask != null) {
                for (int i = 0; i < payload.length; i++) payload[i] ^= mask[i & 3];
            }
            switch (opcode) {
                case 0x8: // close
                    try {
                        frame(0x8, payload, payload.length);
                    } catch (IOException ignored) {
                        // already gone
                    }
                    return null;
                case 0x9: // ping
                    frame(0xA, payload, payload.length);
                    continue;
                case 0xA: // pong
                    continue;
                case 0x1: // text
                case 0x2: // binary
                    message = new ByteArrayOutputStream(payload.length);
                    message.write(payload);
                    break;
                case 0x0: // continuation
                    if (message == null) throw new IOException("a continuation without a message");
                    if (message.size() + payload.length > MAX) throw new IOException("a message too large");
                    message.write(payload);
                    break;
                default:
                    throw new IOException(String.format(Locale.ROOT, "unknown opcode %d", opcode));
            }
            if (fin) return message.toString("UTF-8");
        }
    }

    void send(String text) throws IOException {
        byte[] data = text.getBytes(StandardCharsets.UTF_8);
        frame(0x1, data, data.length);
    }

    /** One frame, masked as a client's must be, written whole under the lock. */
    private void frame(int opcode, byte[] data, int len) throws IOException {
        byte[] mask = new byte[4];
        RANDOM.nextBytes(mask);
        synchronized (sending) {
            out.write(0x80 | opcode);
            if (len < 126) {
                out.write(0x80 | len);
            } else if (len < 65536) {
                out.write(0x80 | 126);
                out.write(len >>> 8);
                out.write(len & 0xff);
            } else {
                out.write(0x80 | 127);
                long l = len;
                for (int i = 7; i >= 0; i--) out.write((int) (l >>> (8 * i)) & 0xff);
            }
            out.write(mask);
            byte[] chunk = new byte[64 * 1024];
            for (int off = 0; off < len; off += chunk.length) {
                int n = Math.min(chunk.length, len - off);
                for (int i = 0; i < n; i++) chunk[i] = (byte) (data[off + i] ^ mask[(off + i) & 3]);
                out.write(chunk, 0, n);
            }
            out.flush();
        }
    }

    private int read() throws IOException {
        int b = in.read();
        if (b < 0) throw new EOFException("the hub closed the connection");
        return b;
    }

    private void readFully(byte[] b) throws IOException {
        int off = 0;
        while (off < b.length) {
            int n = in.read(b, off, b.length - off);
            if (n < 0) throw new EOFException("the hub closed the connection");
            off += n;
        }
    }

    @Override
    public void close() {
        try {
            socket.close();
        } catch (IOException ignored) {
            // closed already
        }
    }
}
