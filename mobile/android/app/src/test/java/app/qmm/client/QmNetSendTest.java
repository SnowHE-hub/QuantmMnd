package app.qmm.client;

import static org.junit.Assert.assertArrayEquals;
import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertNull;
import static org.junit.Assert.assertTrue;

import org.junit.After;
import org.junit.Test;

import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.Closeable;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.InetAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.net.SocketTimeoutException;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.concurrent.atomic.AtomicInteger;

import javax.net.ssl.SSLException;
import javax.net.ssl.SSLHandshakeException;

/**
 * QmNetSend 的行为测试（C11.1，Judge C11 的 B-3、S-3、S-4，以及变异 C5、C6c、C6d、C9、C10 的测试缺口）。
 * 两种对象：
 *   - 本机回环上起的小 HTTP 服务器（明文，只为核对请求真的发出去了、发了什么）。用的是 JDK 自己的 HttpURLConnection：
 *     请求方法、缓存、请求体这些设置挪到 connect() 之后，JDK 会抛"已经连上"，请求整个失败，测试就报警；
 *   - 假连接（不联网）：模拟局域网连接超时、证书不对、连上之后被复位，用来核对换不换地址、局域网探几次、花多久。
 */
public class QmNetSendTest {

    private final List<Closeable> open = new ArrayList<>();

    @After
    public void closeAll() throws IOException {
        for (Closeable c : open) c.close();
    }

    // ---------------------------------------------------------------- 本机回环上的小服务器

    /** 收到什么都记下来，答一个 200 "ok"，答完就关连接 */
    static final class Mini implements Closeable {
        final ServerSocket ss;
        final List<String> lines = Collections.synchronizedList(new ArrayList<>());
        final List<Map<String, String>> heads = Collections.synchronizedList(new ArrayList<>());
        final List<byte[]> bodies = Collections.synchronizedList(new ArrayList<>());

        Mini() throws IOException {
            ss = new ServerSocket(0, 50, InetAddress.getLoopbackAddress());
            Thread t = new Thread(() -> {
                while (!ss.isClosed()) {
                    try (Socket s = ss.accept()) {
                        handle(s);
                    } catch (IOException e) {
                        // 关掉了
                    }
                }
            });
            t.setDaemon(true);
            t.start();
        }

        String base() {
            return "http://127.0.0.1:" + ss.getLocalPort();
        }

        private void handle(Socket s) throws IOException {
            InputStream in = s.getInputStream();
            ByteArrayOutputStream head = new ByteArrayOutputStream();
            int c;
            while ((c = in.read()) >= 0) {
                head.write(c);
                byte[] b = head.toByteArray();
                int n = b.length;
                if (n >= 4 && b[n - 4] == '\r' && b[n - 3] == '\n' && b[n - 2] == '\r' && b[n - 1] == '\n') break;
            }
            String[] rows = new String(head.toByteArray(), StandardCharsets.ISO_8859_1).split("\r\n");
            Map<String, String> h = new HashMap<>();
            for (int i = 1; i < rows.length; i++) {
                int k = rows[i].indexOf(':');
                if (k > 0) h.put(rows[i].substring(0, k).trim().toLowerCase(Locale.ROOT), rows[i].substring(k + 1).trim());
            }
            int len = h.containsKey("content-length") ? Integer.parseInt(h.get("content-length")) : 0;
            byte[] body = new byte[len];
            int got = 0;
            while (got < len) {
                int r = in.read(body, got, len - got);
                if (r < 0) break;
                got += r;
            }
            lines.add(rows[0]);
            heads.add(h);
            bodies.add(body);
            OutputStream out = s.getOutputStream();
            out.write("HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nX-Qm-Sha256: abc\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok".getBytes(StandardCharsets.ISO_8859_1));
            out.flush();
        }

        @Override
        public void close() throws IOException {
            ss.close();
        }
    }

    private Mini mini() throws IOException {
        Mini m = new Mini();
        open.add(m);
        return m;
    }

    private static final QmNetSend.Opener REAL = url -> (HttpURLConnection) new URL(url).openConnection();

    private static Map<String, String> signed() {
        Map<String, String> h = new LinkedHashMap<>();
        h.put("X-QM-Device", "d000000000001");
        h.put("X-QM-Signature", "c2ln");
        h.put("Content-Type", "application/json");
        h.put("Cookie", "不该带出去");
        h.put("Authorization", "不该带出去");
        return h;
    }

    @Test
    public void postBodyArrivesWhole() throws IOException {
        Mini m = mini();
        byte[] body = "{\"item_id\":\"x\",\"did\":\"照做\"}".getBytes(StandardCharsets.UTF_8);
        QmNetSend.Result r = QmNetSend.send(REAL, new QmNetRoute.State(), Collections.singletonList(m.base()), true, 0, "POST", "/m/v1/me/actions", signed(), body);
        assertTrue(r.error, r.ok());
        assertEquals(200, r.status);
        assertEquals(1, m.lines.size());
        assertEquals("POST /m/v1/me/actions HTTP/1.1", m.lines.get(0));
        assertArrayEquals("请求体一个字节不少地到了", body, m.bodies.get(0));
        assertEquals(String.valueOf(body.length), m.heads.get(0).get("content-length"));
    }

    @Test
    public void getAndPostReallyWork() throws IOException {
        Mini m = mini();
        QmNetSend.Result r = QmNetSend.send(REAL, new QmNetRoute.State(), Collections.singletonList(m.base()), true, 0, "GET", "/m/v1/sync/latest", signed(), null);
        assertTrue(r.error, r.ok());
        assertEquals(200, r.status);
        assertArrayEquals("ok".getBytes(StandardCharsets.ISO_8859_1), r.body);
        assertEquals("abc", r.headers.get("x-qm-sha256"));
        assertEquals("GET /m/v1/sync/latest HTTP/1.1", m.lines.get(0));
        Map<String, String> h = m.heads.get(0);
        // 只带设备签名的头和内容类型，别的一概不带；不带请求体
        assertEquals("d000000000001", h.get("x-qm-device"));
        assertEquals("c2ln", h.get("x-qm-signature"));
        assertNull(h.get("cookie"));
        assertNull(h.get("authorization"));
        assertEquals(0, m.bodies.get(0).length);
        QmNetSend.Result p = QmNetSend.send(REAL, new QmNetRoute.State(), Collections.singletonList(m.base()), true, 0, "POST", "/m/v1/me/seen", signed(), new byte[0]);
        assertTrue(p.error, p.ok());
        assertEquals("POST /m/v1/me/seen HTTP/1.1", m.lines.get(1));
    }

    @Test
    public void probeIsABareGet() throws IOException {
        Mini m = mini();
        QmNetSend.Result r = QmNetSend.probe(REAL, m.base());
        assertTrue(r.error, r.ok());
        assertEquals("GET /m/v1/ping HTTP/1.1", m.lines.get(0));
        assertEquals(0, m.bodies.get(0).length);
        for (String k : m.heads.get(0).keySet()) assertFalse("自检不带签名头：" + k, k.startsWith("x-qm-"));
        String cl = m.heads.get(0).get("content-length");
        assertTrue("自检不带内容", cl == null || cl.equals("0"));
    }

    // ---------------------------------------------------------------- 假连接：不联网，模拟各种失败

    /** 假连接的行为 */
    enum Kind { OK, CONNECT_TIMEOUT, BAD_CERT, RESET_AFTER, TLS_RESET_AFTER }

    static final class FakeConn extends HttpURLConnection {
        final Kind kind;
        final Fake owner;

        FakeConn(URL u, Kind kind, Fake owner) {
            super(u);
            this.kind = kind;
            this.owner = owner;
        }

        @Override
        public void connect() throws IOException {
            owner.connectTimeouts.add(getConnectTimeout());
            owner.readTimeouts.add(getReadTimeout());
            if (kind == Kind.CONNECT_TIMEOUT) {
                owner.sleep(getConnectTimeout());
                throw new SocketTimeoutException("connect timed out");
            }
            if (kind == Kind.BAD_CERT) throw new SSLHandshakeException("证书不被信任");
            connected = true;
        }

        @Override
        public int getResponseCode() throws IOException {
            if (kind == Kind.RESET_AFTER) throw new IOException("Connection reset");
            if (kind == Kind.TLS_RESET_AFTER) throw new SSLException("Read error: Connection reset by peer");
            owner.sleep(5);
            return 200;
        }

        @Override
        public InputStream getInputStream() {
            return new ByteArrayInputStream("ok".getBytes(StandardCharsets.ISO_8859_1));
        }

        @Override
        public OutputStream getOutputStream() {
            return new ByteArrayOutputStream();
        }

        @Override
        public Map<String, List<String>> getHeaderFields() {
            return Collections.singletonMap("X-QM-Sha256", Collections.singletonList("abc"));
        }

        @Override
        public void disconnect() {}

        @Override
        public boolean usingProxy() {
            return false;
        }
    }

    /** 两个假地址：https://lan.test（局域网）和 https://ts.test（Tailscale）。记下每个地址试了几次、用的超时，并按假时钟计时 */
    static final class Fake implements QmNetSend.Opener {
        Kind lan = Kind.OK;
        Kind ts = Kind.OK;
        final AtomicInteger lanTries = new AtomicInteger();
        final AtomicInteger tsTries = new AtomicInteger();
        final List<Integer> connectTimeouts = Collections.synchronizedList(new ArrayList<>());
        final List<Integer> readTimeouts = Collections.synchronizedList(new ArrayList<>());
        /** 假时钟：每次"等"都加到这里，不真的睡 */
        long clock = 0;

        void sleep(long ms) {
            clock += ms;
        }

        @Override
        public HttpURLConnection open(String url) throws IOException {
            boolean isLan = url.startsWith(LAN);
            (isLan ? lanTries : tsTries).incrementAndGet();
            return new FakeConn(new URL(url), isLan ? lan : ts, this);
        }
    }

    static final String LAN = "https://lan.test:8443";
    static final String TS = "https://ts.test:8443";
    static final List<String> BOTH = Arrays.asList(LAN, TS);

    private static QmNetSend.Result get(Fake f, QmNetRoute.State st, boolean wifi) {
        return QmNetSend.send(f, st, BOTH, wifi, f.clock, "GET", "/m/v1/sync/latest", new HashMap<>(), null);
    }

    @Test
    public void certificateErrorNeverMovesOn() {
        Fake f = new Fake();
        f.lan = Kind.BAD_CERT;
        for (String method : new String[] {"GET", "POST"}) {
            QmNetSend.Result r = QmNetSend.send(f, new QmNetRoute.State(), BOTH, true, 0, method, "/m/v1/me/actions", new HashMap<>(), new byte[] {1});
            assertEquals("tls", r.error);
        }
        assertEquals("证书不对：Tailscale 一次也没试", 0, f.tsTries.get());
    }

    @Test
    public void probeTriesOnlyTheGivenAddress() {
        Fake f = new Fake();
        f.lan = Kind.CONNECT_TIMEOUT;
        assertEquals("network", QmNetSend.probe(f, LAN).error);
        assertEquals(1, f.lanTries.get());
        assertEquals("自检不换地址", 0, f.tsTries.get());
        f.lan = Kind.BAD_CERT;
        assertEquals("tls", QmNetSend.probe(f, LAN).error);
        assertTrue(QmNetSend.probe(f, TS).ok());
    }

    @Test
    public void awaySyncProbesLanOnce() {
        // 在外面：局域网地址静默丢包（每次要等满连接超时），Tailscale 正常。一次完整同步大约 26 个请求
        Fake away = new Fake();
        away.lan = Kind.CONNECT_TIMEOUT;
        QmNetRoute.State st = new QmNetRoute.State();
        st.newRound();
        for (int i = 0; i < 26; i++) {
            QmNetSend.Result r = get(away, st, true);
            assertTrue(r.error, r.ok());
            assertEquals(1, r.via);
        }
        assertEquals("这一轮只探一次局域网", 1, away.lanTries.get());
        assertEquals(26, away.tsTries.get());
        assertEquals(1, st.lastGood());
        assertTrue("局域网的连接超时不到 1 秒：" + away.connectTimeouts.get(0), away.connectTimeouts.get(0) < 1000);

        // 在家：局域网正常，全部走局域网
        Fake home = new Fake();
        QmNetRoute.State hs = new QmNetRoute.State();
        hs.newRound();
        for (int i = 0; i < 26; i++) assertEquals(0, get(home, hs, true).via);
        assertEquals(0, home.tsTries.get());
        // 同一量级：在外面多出来的只有一次局域网的连接超时（不到 1 秒），不是每个请求 3 秒
        assertTrue("在外面 " + away.clock + " ms，在家 " + home.clock + " ms", away.clock - home.clock < 1000);

        // 下一次同步：重新先试局域网（回到家就走局域网）
        away.lan = Kind.OK;
        st.newRound();
        assertEquals(0, get(away, st, true).via);
        assertEquals(2, away.lanTries.get());
    }

    @Test
    public void lanFailureOutsideASyncIsRememberedForAWhile() {
        Fake f = new Fake();
        f.lan = Kind.CONNECT_TIMEOUT;
        QmNetRoute.State st = new QmNetRoute.State();
        st.newRound();
        assertEquals(1, get(f, st, true).via);
        // 同步之外（例如记一条）：10 分钟内直接走 Tailscale
        f.clock += 5 * 60 * 1000L;
        assertEquals(1, get(f, st, true).via);
        assertEquals(1, f.lanTries.get());
        // 过了 10 分钟：再试一次局域网
        f.clock += 6 * 60 * 1000L;
        assertEquals(1, get(f, st, true).via);
        assertEquals(2, f.lanTries.get());
    }

    @Test
    public void notOnWifiSkipsLan() {
        Fake f = new Fake();
        QmNetRoute.State st = new QmNetRoute.State();
        st.newRound();
        QmNetSend.Result r = get(f, st, false);
        assertTrue(r.ok());
        assertEquals(1, r.via);
        assertEquals("只有移动数据：局域网一次也不试", 0, f.lanTries.get());
        // 只配了一个地址时没有可跳的：照样试它
        QmNetSend.Result one = QmNetSend.send(f, st, Collections.singletonList(LAN), false, 0, "GET", "/m/v1/sync/latest", new HashMap<>(), null);
        assertTrue(one.ok());
        assertEquals(1, f.lanTries.get());
    }

    @Test
    public void brokenPooledConnectionGetMovesOnPostDoesNot() {
        Fake f = new Fake();
        f.lan = Kind.RESET_AFTER;
        QmNetSend.Result g = get(f, new QmNetRoute.State(), true);
        assertTrue("GET：连上之后坏了，换 Tailscale 再试", g.ok());
        assertEquals(1, g.via);
        assertEquals(1, f.tsTries.get());
        QmNetSend.Result p = QmNetSend.send(f, new QmNetRoute.State(), BOTH, true, 0, "POST", "/m/v1/me/actions", new HashMap<>(), new byte[] {1});
        assertEquals("POST：连上之后出错不换地址（请求可能已经到了网关），由上层用同一个幂等编号重发", "network", p.error);
        assertEquals(1, f.tsTries.get());
        // 握手之后 TLS 层的复位不是证书问题：GET 照样换地址，不报 tls
        f.lan = Kind.TLS_RESET_AFTER;
        QmNetSend.Result t = get(f, new QmNetRoute.State(), true);
        assertTrue(t.ok());
        assertEquals(1, t.via);
    }

    @Test
    public void handshakeStallTimeoutIsShortOnTheLan() {
        Fake f = new Fake();
        get(f, new QmNetRoute.State(), true);
        assertTrue("局域网的握手（读超时）不超过 5 秒：" + f.readTimeouts.get(0), f.readTimeouts.get(0) <= 5000);
        assertTrue(f.connectTimeouts.get(0) < 1000);
        f.lan = Kind.CONNECT_TIMEOUT;
        get(f, new QmNetRoute.State(), true);
        // 最后一个地址（Tailscale）用长的超时
        assertEquals(10000, (int) f.connectTimeouts.get(f.connectTimeouts.size() - 1));
        assertEquals(20000, (int) f.readTimeouts.get(f.readTimeouts.size() - 1));
    }
}
