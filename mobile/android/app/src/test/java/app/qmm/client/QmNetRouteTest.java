package app.qmm.client;

import static org.junit.Assert.assertArrayEquals;
import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;

import org.junit.Test;

import java.util.Arrays;
import java.util.Collections;

public class QmNetRouteTest {

    @Test
    public void lanFirstThenTailscale() {
        assertEquals(Arrays.asList("https://192.168.1.20:8443", "https://100.101.102.103:8443"), QmNetRoute.bases("https://192.168.1.20:8443", "https://100.101.102.103:8443"));
        assertEquals(Collections.singletonList("https://192.168.1.20:8443"), QmNetRoute.bases("https://192.168.1.20:8443", ""));
        assertEquals(Collections.singletonList("https://a.test"), QmNetRoute.bases("https://a.test", "https://a.test"));
        assertEquals(Collections.emptyList(), QmNetRoute.bases("", ""));
    }

    @Test
    public void whichFailuresMoveToTheNextAddress() {
        assertTrue("握手之前连不上：换地址", QmNetRoute.moveOn(QmNetRoute.CONNECT, "GET"));
        assertTrue(QmNetRoute.moveOn(QmNetRoute.CONNECT, "POST"));
        assertFalse("证书不对：立刻报，不换地址", QmNetRoute.moveOn(QmNetRoute.TLS, "GET"));
        assertFalse(QmNetRoute.moveOn(QmNetRoute.TLS, "POST"));
        assertTrue("连上之后出错：GET 换地址再试", QmNetRoute.moveOn(QmNetRoute.AFTER, "GET"));
        assertFalse("连上之后出错：POST 不换", QmNetRoute.moveOn(QmNetRoute.AFTER, "POST"));
    }

    @Test
    public void shortTimeoutsExceptOnTheLastAddress() {
        assertEquals(800, QmNetRoute.connectTimeoutMs(0, 2));
        assertEquals(10000, QmNetRoute.connectTimeoutMs(1, 2));
        assertEquals(10000, QmNetRoute.connectTimeoutMs(0, 1));
        assertEquals(5000, QmNetRoute.readTimeoutMs(0, 2));
        assertEquals(20000, QmNetRoute.readTimeoutMs(1, 2));
        assertEquals(20000, QmNetRoute.readTimeoutMs(0, 1));
    }

    @Test
    public void lanFirstEveryRoundUnlessItFailedThisRound() {
        QmNetRoute.State st = new QmNetRoute.State();
        st.newRound();
        assertArrayEquals(new int[] {0, 1}, st.order(2, true, 0));
        assertArrayEquals("只有移动数据：跳过局域网", new int[] {1}, st.order(2, false, 0));
        assertArrayEquals("只有一个地址", new int[] {0}, st.order(1, false, 0));
        st.lanFailed(1000);
        assertArrayEquals("这一轮局域网连不上过：直接走 Tailscale", new int[] {1}, st.order(2, true, 2000));
        st.newRound();
        assertArrayEquals("下一轮：先试局域网", new int[] {0, 1}, st.order(2, true, 3000));
        st.lanFailed(4000);
        assertArrayEquals(new int[] {1}, st.order(2, true, 4000 + QmNetRoute.LAN_RETRY_MS - 1));
        assertArrayEquals("过了 10 分钟：再试局域网", new int[] {0, 1}, st.order(2, true, 4000 + QmNetRoute.LAN_RETRY_MS));
        st.succeeded(0);
        assertEquals(0, st.lastGood());
    }
}
