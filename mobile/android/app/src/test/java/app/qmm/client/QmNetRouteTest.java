package app.qmm.client;

import static org.junit.Assert.assertEquals;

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
    public void onlyConnectFailuresMoveToTheNextAddress() {
        assertEquals("局域网连不上：试 Tailscale", 1, QmNetRoute.next(0, 2, QmNetRoute.CONNECT));
        assertEquals("最后一个也连不上：不再试", -1, QmNetRoute.next(1, 2, QmNetRoute.CONNECT));
        assertEquals("证书不对：立刻报，不换地址", -1, QmNetRoute.next(0, 2, QmNetRoute.TLS));
        assertEquals("连上之后出错：不换地址", -1, QmNetRoute.next(0, 2, QmNetRoute.AFTER));
        assertEquals("只有一个地址", -1, QmNetRoute.next(0, 1, QmNetRoute.CONNECT));
    }

    @Test
    public void shortConnectTimeoutExceptOnTheLastAddress() {
        assertEquals(3000, QmNetRoute.connectTimeoutMs(0, 2));
        assertEquals(10000, QmNetRoute.connectTimeoutMs(1, 2));
        assertEquals(10000, QmNetRoute.connectTimeoutMs(0, 1));
    }
}
