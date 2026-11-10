package app.qmm.client;

import android.app.Activity;
import android.view.WindowManager;

import com.getcapacitor.JSObject;
import com.getcapacitor.Plugin;
import com.getcapacitor.PluginCall;
import com.getcapacitor.PluginMethod;
import com.getcapacitor.annotation.CapacitorPlugin;

/**
 * 禁止截图和录屏的原生薄层。窗口带 FLAG_SECURE 时，
 * 系统拒绝截图和录屏，最近任务里的缩略图也不显示内容。
 *
 * 这个标志在 MainActivity.onCreate 里默认就加上了。这里只做两件事：
 * 页面明确声明没有个人层内容时关掉它；页面要求保护时重新加上。
 * 返回值不是"我照做了"，而是做完之后从窗口属性里读回来的真实状态，
 * 网页一侧拿它决定个人内容能不能画出来。
 */
@CapacitorPlugin(name = "PrivacyScreen")
public class PrivacyScreenPlugin extends Plugin {

    @PluginMethod
    public void setSecure(final PluginCall call) {
        // 参数缺失时按"要保护"处理。
        final boolean enabled = !Boolean.FALSE.equals(call.getBoolean("enabled", Boolean.TRUE));
        final Activity activity = getActivity();
        if (activity == null) {
            call.reject("no activity");
            return;
        }
        activity.runOnUiThread(() -> {
            try {
                if (enabled) {
                    activity.getWindow().addFlags(WindowManager.LayoutParams.FLAG_SECURE);
                } else {
                    activity.getWindow().clearFlags(WindowManager.LayoutParams.FLAG_SECURE);
                }
                int flags = activity.getWindow().getAttributes().flags;
                JSObject ret = new JSObject();
                ret.put("enabled", (flags & WindowManager.LayoutParams.FLAG_SECURE) != 0);
                call.resolve(ret);
            } catch (RuntimeException e) {
                call.reject("failed");
            }
        });
    }
}
