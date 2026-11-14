package app.qmm.client;

import android.app.KeyguardManager;
import android.content.Context;
import android.os.Build;
import android.os.CancellationSignal;
import android.security.keystore.KeyGenParameterSpec;
import android.security.keystore.KeyInfo;
import android.security.keystore.KeyProperties;
import android.util.Base64;

import com.getcapacitor.JSObject;
import com.getcapacitor.Plugin;
import com.getcapacitor.PluginCall;
import com.getcapacitor.PluginMethod;
import com.getcapacitor.annotation.CapacitorPlugin;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.math.BigInteger;
import java.nio.ByteBuffer;
import java.nio.charset.StandardCharsets;
import java.security.KeyFactory;
import java.security.KeyPair;
import java.security.KeyPairGenerator;
import java.security.KeyStore;
import java.security.PrivateKey;
import java.security.Signature;
import java.security.interfaces.ECPublicKey;
import java.security.spec.ECGenParameterSpec;
import java.util.regex.Pattern;

import javax.crypto.Cipher;
import javax.crypto.KeyGenerator;
import javax.crypto.SecretKey;
import javax.crypto.spec.GCMParameterSpec;

/**
 * 原生安全薄层。三件事，全部用 Android Keystore，不依赖任何第三方库：
 *
 * 1. 设备签名密钥：P-256，在 Keystore 里生成，不可导出。网页一侧只能拿到公钥和签名结果，拿不到私钥。
 *    签名是 ECDSA-SHA256，返回 r‖s（各 32 字节），与网关要求的写法一致。
 * 2. 加密存储：快照缓存和待发队列用一把 Keystore 里的 AES-256-GCM 密钥加密后写进应用私有目录。
 *    每份文件带保存时刻；读的时候可以给出最长保留时长，超过就删掉并报"已过期"。
 *    文件名和保存时刻作为附加认证数据，换名字、改时刻都会解密失败。
 * 3. 解锁：涉及个人内容的页面先过系统的指纹（Class 3）或设备凭据确认。
 *
 * wipe 把两把密钥和全部文件删掉；设备被吊销时调用。
 * 应用数据不进系统备份（清单里 allowBackup=false，备份规则全部排除），Keystore 里的密钥本来就不随备份走。
 */
@CapacitorPlugin(name = "QmVault")
public class QmVaultPlugin extends Plugin {

    private static final String KS = "AndroidKeyStore";
    private static final String SIGN_ALIAS = "qmm.device.sign.v1";
    private static final String ENC_ALIAS = "qmm.store.aes.v1";
    private static final Pattern NAME = Pattern.compile("^[a-z0-9_]{1,32}$");
    private static final byte[] MAGIC = {'Q', 'M', 'V', '1'};
    private static final int MAX_BYTES = 8 * 1024 * 1024;

    private static KeyStore keyStore() throws Exception {
        KeyStore ks = KeyStore.getInstance(KS);
        ks.load(null);
        return ks;
    }

    private File dir() {
        File d = new File(getContext().getFilesDir(), "vault");
        if (!d.isDirectory() && !d.mkdirs()) throw new IllegalStateException("vault dir");
        return d;
    }

    // ------------------------------------------------------------------ 设备签名密钥

    /** 未压缩点：0x04 ‖ X(32) ‖ Y(32) */
    private static byte[] rawPoint(ECPublicKey pub) {
        byte[] out = new byte[65];
        out[0] = 4;
        copyFixed(pub.getW().getAffineX(), out, 1);
        copyFixed(pub.getW().getAffineY(), out, 33);
        return out;
    }

    private static void copyFixed(BigInteger v, byte[] out, int off) {
        byte[] b = v.toByteArray();
        int start = b.length > 32 ? b.length - 32 : 0;
        int len = b.length - start;
        System.arraycopy(b, start, out, off + 32 - len, len);
    }

    /** DER 的 SEQUENCE{INTEGER r, INTEGER s} 转成 r‖s 各 32 字节 */
    static byte[] derToRaw(byte[] der) {
        ByteBuffer bb = ByteBuffer.wrap(der);
        if (bb.get() != 0x30) throw new IllegalArgumentException("der");
        readLen(bb);
        byte[] out = new byte[64];
        for (int i = 0; i < 2; i++) {
            if (bb.get() != 0x02) throw new IllegalArgumentException("der");
            int len = readLen(bb);
            byte[] v = new byte[len];
            bb.get(v);
            copyFixed(new BigInteger(1, v), out, i * 32);
        }
        return out;
    }

    private static int readLen(ByteBuffer bb) {
        int b = bb.get() & 0xff;
        if (b < 0x80) return b;
        int n = b & 0x7f;
        int len = 0;
        for (int i = 0; i < n; i++) len = (len << 8) | (bb.get() & 0xff);
        return len;
    }

    @PluginMethod
    public void hasSigningKey(PluginCall call) {
        try {
            JSObject ret = new JSObject();
            KeyStore ks = keyStore();
            boolean present = ks.containsAlias(SIGN_ALIAS);
            ret.put("present", present);
            // 装机当天要核对一眼：签名密钥是不是在安全硬件（TEE 或 StrongBox）里（装机前清单 D4）
            if (present) ret.put("hardwareBacked", insideSecureHardware((PrivateKey) ks.getKey(SIGN_ALIAS, null)));
            call.resolve(ret);
        } catch (Exception e) {
            call.reject("keystore");
        }
    }

    /** 生成一把新的设备密钥（旧的删掉），返回公钥。配对时调用。 */
    @PluginMethod
    public void generateSigningKey(PluginCall call) {
        try {
            KeyStore ks = keyStore();
            if (ks.containsAlias(SIGN_ALIAS)) ks.deleteEntry(SIGN_ALIAS);
            KeyPairGenerator g = KeyPairGenerator.getInstance(KeyProperties.KEY_ALGORITHM_EC, KS);
            g.initialize(new KeyGenParameterSpec.Builder(SIGN_ALIAS, KeyProperties.PURPOSE_SIGN)
                    .setAlgorithmParameterSpec(new ECGenParameterSpec("secp256r1"))
                    .setDigests(KeyProperties.DIGEST_SHA256)
                    .build());
            KeyPair kp = g.generateKeyPair();
            JSObject ret = new JSObject();
            ret.put("publicKey", Base64.encodeToString(rawPoint((ECPublicKey) kp.getPublic()), Base64.NO_WRAP));
            ret.put("hardwareBacked", insideSecureHardware(kp.getPrivate()));
            call.resolve(ret);
        } catch (Exception e) {
            call.reject("keygen");
        }
    }

    @SuppressWarnings("deprecation")
    private static boolean insideSecureHardware(PrivateKey key) {
        try {
            KeyInfo info = KeyFactory.getInstance(key.getAlgorithm(), KS).getKeySpec(key, KeyInfo.class);
            if (Build.VERSION.SDK_INT >= 31) {
                return info.getSecurityLevel() != KeyProperties.SECURITY_LEVEL_SOFTWARE;
            }
            return info.isInsideSecureHardware();
        } catch (Exception e) {
            return false;
        }
    }

    /** 对给定的字节签名。私钥不出 Keystore。 */
    @PluginMethod
    public void sign(PluginCall call) {
        String msg = call.getString("message");
        if (msg == null) {
            call.reject("message");
            return;
        }
        try {
            PrivateKey key = (PrivateKey) keyStore().getKey(SIGN_ALIAS, null);
            if (key == null) {
                call.reject("nokey");
                return;
            }
            Signature s = Signature.getInstance("SHA256withECDSA");
            s.initSign(key);
            s.update(Base64.decode(msg, Base64.DEFAULT));
            JSObject ret = new JSObject();
            ret.put("signature", Base64.encodeToString(derToRaw(s.sign()), Base64.NO_WRAP));
            call.resolve(ret);
        } catch (Exception e) {
            call.reject("sign");
        }
    }

    // ------------------------------------------------------------------ 加密存储

    private static SecretKey encKey() throws Exception {
        KeyStore ks = keyStore();
        if (!ks.containsAlias(ENC_ALIAS)) {
            KeyGenerator g = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, KS);
            g.init(new KeyGenParameterSpec.Builder(ENC_ALIAS, KeyProperties.PURPOSE_ENCRYPT | KeyProperties.PURPOSE_DECRYPT)
                    .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                    .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                    .setKeySize(256)
                    .build());
            return g.generateKey();
        }
        return (SecretKey) ks.getKey(ENC_ALIAS, null);
    }

    private static byte[] aad(String name, long savedAt) {
        return (name + "\n" + savedAt).getBytes(StandardCharsets.UTF_8);
    }

    private String checkedName(PluginCall call) {
        String name = call.getString("name");
        if (name == null || !NAME.matcher(name).matches()) {
            call.reject("name");
            return null;
        }
        return name;
    }

    @PluginMethod
    public void put(PluginCall call) {
        String name = checkedName(call);
        if (name == null) return;
        String data = call.getString("data");
        if (data == null) {
            call.reject("data");
            return;
        }
        try {
            byte[] plain = data.getBytes(StandardCharsets.UTF_8);
            if (plain.length > MAX_BYTES) {
                call.reject("too_large");
                return;
            }
            long savedAt = System.currentTimeMillis();
            Cipher c = Cipher.getInstance("AES/GCM/NoPadding");
            c.init(Cipher.ENCRYPT_MODE, encKey());
            c.updateAAD(aad(name, savedAt));
            byte[] ct = c.doFinal(plain);
            byte[] iv = c.getIV();
            File tmp = new File(dir(), name + ".tmp");
            try (FileOutputStream out = new FileOutputStream(tmp)) {
                out.write(MAGIC);
                out.write(ByteBuffer.allocate(8).putLong(savedAt).array());
                out.write(iv.length);
                out.write(iv);
                out.write(ct);
                out.getFD().sync();
            }
            if (!tmp.renameTo(new File(dir(), name + ".bin"))) throw new IllegalStateException("rename");
            JSObject ret = new JSObject();
            ret.put("savedAt", savedAt);
            call.resolve(ret);
        } catch (Exception e) {
            call.reject("put");
        }
    }

    /**
     * 读一份。maxAgeMs 给了并且这份已经超过这个时长：删掉它，返回 expired=true，不返回内容。
     * 解密失败（文件被动过、密钥不在了）同样删掉，返回 found=false。
     */
    @PluginMethod
    public void get(PluginCall call) {
        String name = checkedName(call);
        if (name == null) return;
        JSObject ret = new JSObject();
        File f = new File(dir(), name + ".bin");
        if (!f.isFile()) {
            ret.put("found", false);
            ret.put("expired", false);
            call.resolve(ret);
            return;
        }
        try {
            byte[] all = readAll(f);
            ByteBuffer bb = ByteBuffer.wrap(all);
            byte[] magic = new byte[4];
            bb.get(magic);
            if (!java.util.Arrays.equals(magic, MAGIC)) throw new IllegalStateException("magic");
            long savedAt = bb.getLong();
            Double maxAge = call.getDouble("maxAgeMs");
            long age = System.currentTimeMillis() - savedAt;
            // 保存时刻在未来（手机时间被往回拨过）也按过期处理。
            if (maxAge != null && (age > maxAge || age < -60_000L)) {
                f.delete();
                ret.put("found", false);
                ret.put("expired", true);
                ret.put("savedAt", savedAt);
                call.resolve(ret);
                return;
            }
            int ivLen = bb.get() & 0xff;
            byte[] iv = new byte[ivLen];
            bb.get(iv);
            byte[] ct = new byte[bb.remaining()];
            bb.get(ct);
            Cipher c = Cipher.getInstance("AES/GCM/NoPadding");
            c.init(Cipher.DECRYPT_MODE, encKey(), new GCMParameterSpec(128, iv));
            c.updateAAD(aad(name, savedAt));
            ret.put("found", true);
            ret.put("expired", false);
            ret.put("savedAt", savedAt);
            ret.put("data", new String(c.doFinal(ct), StandardCharsets.UTF_8));
            call.resolve(ret);
        } catch (Exception e) {
            f.delete();
            ret.put("found", false);
            ret.put("expired", false);
            ret.put("corrupt", true);
            call.resolve(ret);
        }
    }

    private static byte[] readAll(File f) throws Exception {
        try (FileInputStream in = new FileInputStream(f); ByteArrayOutputStream out = new ByteArrayOutputStream()) {
            byte[] buf = new byte[8192];
            int n;
            while ((n = in.read(buf)) > 0) out.write(buf, 0, n);
            return out.toByteArray();
        }
    }

    @PluginMethod
    public void remove(PluginCall call) {
        String name = checkedName(call);
        if (name == null) return;
        new File(dir(), name + ".bin").delete();
        call.resolve();
    }

    /** 全部清掉：两把密钥和所有文件。设备被吊销时调用。 */
    @PluginMethod
    public void wipe(PluginCall call) {
        boolean ok = true;
        try {
            KeyStore ks = keyStore();
            for (String a : new String[]{SIGN_ALIAS, ENC_ALIAS}) {
                if (ks.containsAlias(a)) ks.deleteEntry(a);
            }
        } catch (Exception e) {
            ok = false;
        }
        File[] files = dir().listFiles();
        if (files != null) {
            for (File f : files) ok &= f.delete();
        }
        JSObject ret = new JSObject();
        ret.put("ok", ok);
        call.resolve(ret);
    }

    // ------------------------------------------------------------------ 解锁

    /**
     * 让系统确认是机主本人：指纹（只认 Class 3，二维人脸不算）或设备凭据（锁屏密码）。
     * 返回 ok；不行时给出原因代号：unsupported、not_set_up、cancelled、failed。
     */
    @PluginMethod
    public void unlock(final PluginCall call) {
        final JSObject ret = new JSObject();
        if (Build.VERSION.SDK_INT < 30) {
            ret.put("ok", false);
            ret.put("reason", "unsupported");
            call.resolve(ret);
            return;
        }
        final Context ctx = getContext();
        final int allowed = android.hardware.biometrics.BiometricManager.Authenticators.BIOMETRIC_STRONG
                | android.hardware.biometrics.BiometricManager.Authenticators.DEVICE_CREDENTIAL;
        KeyguardManager km = (KeyguardManager) ctx.getSystemService(Context.KEYGUARD_SERVICE);
        android.hardware.biometrics.BiometricManager bm = ctx.getSystemService(android.hardware.biometrics.BiometricManager.class);
        if (km == null || !km.isDeviceSecure() || bm == null
                || bm.canAuthenticate(allowed) != android.hardware.biometrics.BiometricManager.BIOMETRIC_SUCCESS) {
            ret.put("ok", false);
            ret.put("reason", "not_set_up");
            call.resolve(ret);
            return;
        }
        getActivity().runOnUiThread(() -> {
            try {
                android.hardware.biometrics.BiometricPrompt prompt = new android.hardware.biometrics.BiometricPrompt.Builder(ctx)
                        .setTitle(call.getString("title", "确认是你本人"))
                        .setSubtitle(call.getString("subtitle", ""))
                        .setAllowedAuthenticators(allowed)
                        .build();
                prompt.authenticate(new CancellationSignal(), ctx.getMainExecutor(),
                        new android.hardware.biometrics.BiometricPrompt.AuthenticationCallback() {
                            private boolean done = false;

                            @Override
                            public void onAuthenticationSucceeded(android.hardware.biometrics.BiometricPrompt.AuthenticationResult result) {
                                if (done) return;
                                done = true;
                                ret.put("ok", true);
                                call.resolve(ret);
                            }

                            @Override
                            public void onAuthenticationError(int errorCode, CharSequence errString) {
                                if (done) return;
                                done = true;
                                ret.put("ok", false);
                                ret.put("reason", errorCode == android.hardware.biometrics.BiometricPrompt.BIOMETRIC_ERROR_USER_CANCELED
                                        || errorCode == android.hardware.biometrics.BiometricPrompt.BIOMETRIC_ERROR_CANCELED ? "cancelled" : "failed");
                                call.resolve(ret);
                            }
                        });
            } catch (RuntimeException e) {
                ret.put("ok", false);
                ret.put("reason", "failed");
                call.resolve(ret);
            }
        });
    }
}
