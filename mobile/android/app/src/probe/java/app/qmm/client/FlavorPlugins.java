package app.qmm.client;

import com.getcapacitor.BridgeActivity;

/** 测试应用多一个装机验证插件。 */
final class FlavorPlugins {

    private FlavorPlugins() {}

    static void register(BridgeActivity activity) {
        activity.registerPlugin(QmProbePlugin.class);
    }
}
