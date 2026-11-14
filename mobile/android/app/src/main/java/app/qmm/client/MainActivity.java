package app.qmm.client;

import android.os.Bundle;
import android.view.WindowManager;

import com.getcapacitor.BridgeActivity;

public class MainActivity extends BridgeActivity {

    @Override
    public void onCreate(Bundle savedInstanceState) {
        // 禁止截图默认是开的：在任何内容画出来之前就加上，不等网页一侧来要求。
        // 只有页面明确声明没有个人层内容时，才经 PrivacyScreenPlugin 关掉。
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_SECURE);
        registerPlugin(PrivacyScreenPlugin.class);
        registerPlugin(QmVaultPlugin.class);
        registerPlugin(QmNetPlugin.class);
        registerPlugin(QmAlarmPlugin.class);
        FlavorPlugins.register(this);
        super.onCreate(savedInstanceState);
    }
}
