// SPDX-License-Identifier: MIT
// Copyright (c) 2026 HyperPML
package com.hyperpml.matchdaycalendar.full;

import android.app.Activity;
import android.content.ClipData;
import android.content.ContentResolver;
import android.content.ContentValues;
import android.content.Intent;
import android.content.SharedPreferences;
import android.graphics.Color;
import android.net.Uri;
import android.os.Bundle;
import android.os.Environment;
import android.provider.MediaStore;
import android.view.View;
import android.webkit.JavascriptInterface;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Toast;

import org.json.JSONObject;

import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.StandardCopyOption;
import java.security.MessageDigest;
import java.time.LocalDate;
import java.util.Locale;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.zip.GZIPInputStream;

/**
 * Offline WebView shell for the original full-featured "MatchdaySiu" v4.12.0.
 *
 * The single-file page (with the original portraits, crests, news and full modules)
 * is loaded from assets/index.html. The INTERNET permission is used only by the native
 * daily snapshot updater (HTTPS); the WebView itself still blocks network loads.
 * Downloading the current team's .ics is handed to the small JS bridge below, which
 * saves the file through MediaStore into the public Downloads folder. Ordinary web
 * links are handed to the system browser; the WebView itself stays offline.
 */
public final class MainActivity extends Activity {
    private static final String START_URL = "file:///android_asset/index.html";
    private static final String BRIDGE_NAME = "AndroidCalendar";
    private static final int CHROME_COLOR = Color.rgb(6, 21, 33);
    private static final int SPLASH_COLOR = Color.rgb(8, 37, 30);
    private static final int REQUEST_FILE_CHOOSER = 4101;
    private static final String UPDATE_PREFS = "matchdaysiu_data_updates";
    private static final String UPDATE_DIR_NAME = "updates";
    private static final String UPDATE_SNAPSHOT_NAME = "snapshot.json";
    private static final int MAX_MANIFEST_BYTES = 128 * 1024;
    private static final int MAX_GZIP_BYTES = 8 * 1024 * 1024;
    private static final int MAX_SNAPSHOT_BYTES = 32 * 1024 * 1024;
    // Raw + GitHub API are always fresh. jsDelivr is a fast mirror but caches @main branch refs
    // for hours, so it must only be the last fallback after the two live sources.
    private static final String[] UPDATE_FEED_BASES = {
            "https://raw.githubusercontent.com/HyperPML/MatchdaySiuu-updates/main/",
            "https://api.github.com/repos/HyperPML/MatchdaySiuu-updates/contents/",
            "https://cdn.jsdelivr.net/gh/HyperPML/MatchdaySiuu-updates@main/"
    };

    private WebView webView;
    private ValueCallback<Uri[]> pendingFileCallback;
    private final Object updateLock = new Object();
    private final ExecutorService updateExecutor = Executors.newSingleThreadExecutor();
    private final ExecutorService liveExecutor = Executors.newSingleThreadExecutor();
    private boolean updateCheckRunning = false;
    private volatile String updatedSnapshotJson;
    /** JSON payload for the daily-first-open update flash, read by the page via the JS bridge. */
    private volatile String autoUpdateFlashJson = "";
    private volatile boolean autoFlashActive = false;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        getWindow().setStatusBarColor(CHROME_COLOR);
        getWindow().setNavigationBarColor(CHROME_COLOR);

        webView = new WebView(this);
        webView.setBackgroundColor(SPLASH_COLOR);
        webView.setOverScrollMode(View.OVER_SCROLL_NEVER);

        WebSettings settings = webView.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setAllowFileAccess(true);
        settings.setAllowContentAccess(true);
        settings.setAllowFileAccessFromFileURLs(false);
        settings.setAllowUniversalAccessFromFileURLs(false);
        settings.setBlockNetworkLoads(true);
        settings.setUseWideViewPort(true);
        settings.setLoadWithOverviewMode(true);
        settings.setSupportZoom(false);
        settings.setBuiltInZoomControls(false);
        settings.setDisplayZoomControls(false);
        settings.setMediaPlaybackRequiresUserGesture(true);

        webView.setWebChromeClient(new WebChromeClient() {
            @Override
            public boolean onShowFileChooser(WebView view, ValueCallback<Uri[]> filePathCallback,
                                             FileChooserParams fileChooserParams) {
                if (pendingFileCallback != null) {
                    pendingFileCallback.onReceiveValue(null);
                }
                pendingFileCallback = filePathCallback;
                Intent picker = new Intent(Intent.ACTION_GET_CONTENT);
                picker.addCategory(Intent.CATEGORY_OPENABLE);
                picker.setType("image/*");
                picker.putExtra(Intent.EXTRA_ALLOW_MULTIPLE, false);
                try {
                    startActivityForResult(Intent.createChooser(picker, "选择背景图片"), REQUEST_FILE_CHOOSER);
                    return true;
                } catch (Exception error) {
                    pendingFileCallback = null;
                    if (filePathCallback != null) {
                        filePathCallback.onReceiveValue(null);
                    }
                    Toast.makeText(MainActivity.this, "没有可用的相册或文件选择器", Toast.LENGTH_LONG).show();
                    return false;
                }
            }
        });
        webView.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                return handleNavigation(request.getUrl());
            }

            @Override
            public boolean shouldOverrideUrlLoading(WebView view, String url) {
                return handleNavigation(Uri.parse(url));
            }
        });
        webView.addJavascriptInterface(new AndroidCalendarBridge(this), BRIDGE_NAME);
        setContentView(webView);

        if (savedInstanceState == null || webView.restoreState(savedInstanceState) == null) {
            webView.loadUrl(START_URL);
        }
    }

    /**
     * Keep local blob/file assets inside the WebView, send ordinary web links
     * (news articles, club websites) to the system browser.
     */
    private boolean handleNavigation(Uri uri) {
        if (uri == null) {
            return false;
        }
        String scheme = uri.getScheme();
        if ("file".equals(scheme) || "about".equals(scheme)
                || "blob".equals(scheme) || "data".equals(scheme)) {
            return false;
        }
        if ("http".equals(scheme) || "https".equals(scheme)) {
            try {
                Intent intent = new Intent(Intent.ACTION_VIEW, uri);
                intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                startActivity(intent);
            } catch (Exception ignored) {
                // No browser installed: stay in the app instead of showing an error page.
            }
            return true;
        }
        return true;
    }

    // ───────── 每日数据快照更新（原生 HTTPS，WebView 仍保持离线） ─────────
    @Override
    protected void onResume() {
        super.onResume();
        // 每次回到前台都检查日期标记：同一天只触发一次；隔天后的首次回到前台也会触发。
        maybeAutoCheckForUpdates();
    }

    private void maybeAutoCheckForUpdates() {
        SharedPreferences prefs = getSharedPreferences(UPDATE_PREFS, MODE_PRIVATE);
        String today = LocalDate.now().toString();
        if (today.equals(prefs.getString("last_auto_day", ""))) {
            return;
        }
        prefs.edit()
                .putString("last_auto_day", today)
                .putLong("last_auto_check_ms", System.currentTimeMillis())
                .apply();
        autoFlashActive = true;
        setAutoUpdateFlash("checking", "每日数据更新", "正在获取今日最新数据…");
        requestUpdateCheck(false);
    }

    String getAutoUpdateFlashJson() {
        return autoUpdateFlashJson;
    }

    /** Store the flash state and push it to the page; if the page is not ready, it reads via getAutoUpdateFlash(). */
    private void setAutoUpdateFlash(String state, String message, String detail) {
        try {
            JSONObject packet = new JSONObject();
            packet.put("state", state);
            packet.put("message", message);
            packet.put("detail", detail == null ? "" : detail);
            autoUpdateFlashJson = packet.toString();
        } catch (Exception ignored) {
            autoUpdateFlashJson = "";
        }
        final String payload = autoUpdateFlashJson;
        if (payload.isEmpty()) return;
        runOnUiThread(new Runnable() {
            @Override
            public void run() {
                if (webView == null) return;
                String script = "window.onAutoUpdateFlash && window.onAutoUpdateFlash(" + JSONObject.quote(payload) + ");";
                webView.evaluateJavascript(script, null);
            }
        });
    }

    /** Only the automatic (once-per-day) check shows a result flash; manual checks stay in Settings. */
    private void finishAutoFlash(String state, String message, String detail) {
        if (!autoFlashActive) return;
        autoFlashActive = false;
        setAutoUpdateFlash(state, message, detail);
    }

    private void failAutoFlash() {
        finishAutoFlash("failed", "今日数据更新失败", "继续使用本地快照 · 可在设置里重试");
    }

    private void requestUpdateCheck(final boolean manual) {
        synchronized (updateLock) {
            if (updateCheckRunning) {
                if (manual) {
                    sendUpdateStatus("正在检查更新，请稍候…");
                }
                return;
            }
            updateCheckRunning = true;
        }
        if (manual) {
            autoUpdateFlashJson = "";
            sendUpdateStatus("正在检查更新…");
        }
        try {
            updateExecutor.execute(new Runnable() {
                @Override
                public void run() {
                    try {
                        performUpdateCheck();
                    } catch (Exception error) {
                        sendUpdateStatus("检查更新失败：" + describeError(error));
                        failAutoFlash();
                    } finally {
                        synchronized (updateLock) {
                            updateCheckRunning = false;
                        }
                    }
                }
            });
        } catch (Exception error) {
            synchronized (updateLock) {
                updateCheckRunning = false;
            }
            sendUpdateStatus("检查更新失败：" + describeError(error));
            failAutoFlash();
        }
    }

    private void performUpdateCheck() throws Exception {
        JSONObject manifest = fetchManifest();
        String version = manifest.optString("version", "");
        String snapshotFile = manifest.optString("snapshot_file", "snapshot.json.gz");
        SharedPreferences prefs = getSharedPreferences(UPDATE_PREFS, MODE_PRIVATE);
        File snapshotTarget = updateSnapshotFile();
        String appliedVersion = prefs.getString("applied_version", "");
        String generatedLocal = manifest.optString("generated_local", version);
        if (version.equals(appliedVersion) && snapshotTarget.isFile() && snapshotTarget.length() > 1000) {
            sendUpdateStatus("已是最新数据 · 快照 " + generatedLocal);
            finishAutoFlash("latest", "今日数据已是最新", generatedLocal);
            return;
        }

        // 每个源都会校验 SHA-256 和大小；某个镜像慢、截断或被 CDN 缓存成旧版时自动换下一个源。
        byte[] gz = downloadSnapshot(snapshotFile,
                manifest.optString("snapshot_gz_sha256", ""),
                manifest.optLong("snapshot_gz_size", -1L));
        byte[] snapshot = gunzip(gz, MAX_SNAPSHOT_BYTES);
        if (!sha256Hex(snapshot).equalsIgnoreCase(manifest.optString("snapshot_sha256", ""))) {
            throw new IOException("快照校验失败");
        }
        if (manifest.has("snapshot_size") && manifest.optLong("snapshot_size", -1L) != snapshot.length) {
            throw new IOException("快照大小不符");
        }
        String snapshotText = new String(snapshot, StandardCharsets.UTF_8);
        if (!snapshotText.trim().startsWith("{") || !snapshotText.contains("\"schema_version\"")) {
            throw new IOException("快照内容无效");
        }

        File dir = new File(getFilesDir(), UPDATE_DIR_NAME);
        if (!dir.isDirectory() && !dir.mkdirs()) {
            throw new IOException("无法创建更新目录");
        }
        File temp = new File(dir, UPDATE_SNAPSHOT_NAME + ".tmp");
        try (FileOutputStream out = new FileOutputStream(temp)) {
            out.write(snapshot);
            out.flush();
            out.getFD().sync();
        }
        try {
            Files.move(temp.toPath(), snapshotTarget.toPath(),
                    StandardCopyOption.REPLACE_EXISTING, StandardCopyOption.ATOMIC_MOVE);
        } catch (Exception atomicError) {
            Files.move(temp.toPath(), snapshotTarget.toPath(), StandardCopyOption.REPLACE_EXISTING);
        }
        updatedSnapshotJson = snapshotText;
        prefs.edit()
                .putString("applied_version", version)
                .putString("applied_local", generatedLocal)
                .putString("applied_snapshot_sha256", sha256Hex(snapshot))
                .putLong("last_success_ms", System.currentTimeMillis())
                .apply();

        final String message = "已更新到最新数据 · 快照 " + generatedLocal;
        sendUpdateStatus(message);
        final boolean fromAutoFlash = autoFlashActive;
        finishAutoFlash("updated", "今日数据已更新", generatedLocal);
        runOnUiThread(new Runnable() {
            @Override
            public void run() {
                if (webView != null) {
                    if (!fromAutoFlash) {
                        Toast.makeText(MainActivity.this, message, Toast.LENGTH_LONG).show();
                    }
                    // 重新加载时，页面顶部的同步桥会用新快照替换 football-data。
                    webView.reload();
                }
            }
        });
    }

    public String getUpdatedSnapshotJson() {
        String cached = updatedSnapshotJson;
        if (cached != null) {
            return cached;
        }
        File file = updateSnapshotFile();
        if (!file.isFile()) {
            return "";
        }
        try (FileInputStream in = new FileInputStream(file)) {
            byte[] data = readAll(in, MAX_SNAPSHOT_BYTES);
            String json = new String(data, StandardCharsets.UTF_8);
            updatedSnapshotJson = json;
            return json;
        } catch (Exception error) {
            return "";
        }
    }

    private File updateSnapshotFile() {
        return new File(new File(getFilesDir(), UPDATE_DIR_NAME), UPDATE_SNAPSHOT_NAME);
    }

    private JSONObject fetchManifest() throws Exception {
        Exception last = null;
        long nonce = System.currentTimeMillis();
        for (String base : UPDATE_FEED_BASES) {
            try {
                byte[] data = downloadBytes(feedUrl(base, "manifest.json", nonce), MAX_MANIFEST_BYTES);
                JSONObject manifest = new JSONObject(new String(data, StandardCharsets.UTF_8));
                if (manifest.optInt("schema", 0) != 1) {
                    throw new IOException("更新清单版本不支持");
                }
                if (manifest.optString("version", "").isEmpty()) {
                    throw new IOException("更新清单缺少版本号");
                }
                String snapshotFile = manifest.optString("snapshot_file", "snapshot.json.gz");
                if (!snapshotFile.matches("[A-Za-z0-9._-]+")) {
                    throw new IOException("更新清单文件名无效");
                }
                return manifest;
            } catch (Exception error) {
                last = error;
            }
        }
        if (last != null) {
            throw last;
        }
        throw new IOException("无法连接更新服务器");
    }

    private byte[] downloadSnapshot(String file, String expectedSha, long expectedSize) throws Exception {
        Exception last = null;
        long nonce = System.currentTimeMillis();
        for (String base : UPDATE_FEED_BASES) {
            try {
                byte[] gz = downloadBytes(feedUrl(base, file, nonce), MAX_GZIP_BYTES);
                if (expectedSize >= 0 && gz.length != expectedSize) {
                    throw new IOException("压缩包大小不符");
                }
                if (!sha256Hex(gz).equalsIgnoreCase(expectedSha)) {
                    throw new IOException("压缩包校验失败");
                }
                return gz;
            } catch (Exception error) {
                last = error;
            }
        }
        if (last != null) {
            throw last;
        }
        throw new IOException("无法连接更新服务器");
    }

    private static String feedUrl(String base, String file, long nonce) {
        if (base.contains("api.github.com")) {
            return base + file + "?ref=main&t=" + nonce;
        }
        return base + file + "?t=" + nonce;
    }

    private static byte[] downloadBytes(String address, int maxBytes) throws IOException {
        HttpURLConnection connection = null;
        try {
            URL url = new URL(address);
            if (!"https".equalsIgnoreCase(url.getProtocol())) {
                throw new IOException("只允许 HTTPS 更新源");
            }
            String host = url.getHost();
            boolean githubApi = "api.github.com".equalsIgnoreCase(host);
            connection = (HttpURLConnection) url.openConnection();
            connection.setConnectTimeout(12000);
            // raw is freshest but can stall on some networks; fail over sooner to the live API.
            connection.setReadTimeout("raw.githubusercontent.com".equalsIgnoreCase(host) ? 20000 : 45000);
            connection.setInstanceFollowRedirects(true);
            connection.setUseCaches(false);
            connection.setRequestMethod("GET");
            connection.setRequestProperty("User-Agent", "MatchdaySiu-Android-Updater/1.0");
            connection.setRequestProperty("Accept-Encoding", "identity");
            connection.setRequestProperty("Cache-Control", "no-cache");
            if (githubApi) {
                // The contents API returns raw file bytes with this media type (no base64 JSON wrapper).
                connection.setRequestProperty("Accept", "application/vnd.github.raw+json");
                connection.setRequestProperty("X-GitHub-Api-Version", "2022-11-28");
            } else {
                connection.setRequestProperty("Accept", "application/octet-stream, application/json, */*");
            }
            int code = connection.getResponseCode();
            if (code != HttpURLConnection.HTTP_OK) {
                throw new IOException("HTTP " + code);
            }
            return readAll(connection.getInputStream(), maxBytes);
        } finally {
            if (connection != null) {
                connection.disconnect();
            }
        }
    }

    private static byte[] gunzip(byte[] gz, int maxBytes) throws IOException {
        try (GZIPInputStream in = new GZIPInputStream(new ByteArrayInputStream(gz))) {
            return readAll(in, maxBytes);
        }
    }

    private static byte[] readAll(InputStream in, int maxBytes) throws IOException {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        byte[] buffer = new byte[16384];
        int total = 0;
        int count;
        while ((count = in.read(buffer)) != -1) {
            total += count;
            if (total > maxBytes) {
                throw new IOException("文件超过大小限制");
            }
            out.write(buffer, 0, count);
        }
        return out.toByteArray();
    }

    private static String sha256Hex(byte[] data) throws Exception {
        MessageDigest digest = MessageDigest.getInstance("SHA-256");
        byte[] hashed = digest.digest(data);
        StringBuilder builder = new StringBuilder(hashed.length * 2);
        for (byte value : hashed) {
            builder.append(String.format(Locale.ROOT, "%02x", value & 0xff));
        }
        return builder.toString();
    }

    private static String describeError(Throwable error) {
        String message = error.getMessage();
        if (message == null || message.trim().isEmpty()) {
            message = error.getClass().getSimpleName();
        }
        return message;
    }

    private void sendUpdateStatus(final String message) {
        runOnUiThread(new Runnable() {
            @Override
            public void run() {
                if (webView == null) {
                    return;
                }
                String script = "window.onDataUpdateStatus && window.onDataUpdateStatus(" + JSONObject.quote(message) + ");";
                webView.evaluateJavascript(script, null);
            }
        });
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        if (requestCode == REQUEST_FILE_CHOOSER) {
            ValueCallback<Uri[]> callback = pendingFileCallback;
            pendingFileCallback = null;
            if (callback == null) {
                super.onActivityResult(requestCode, resultCode, data);
                return;
            }
            Uri[] results = null;
            if (resultCode == RESULT_OK && data != null) {
                ClipData clipData = data.getClipData();
                if (clipData != null && clipData.getItemCount() > 0) {
                    // The background image input is single-select; take the first URI.
                    results = new Uri[] { clipData.getItemAt(0).getUri() };
                } else if (data.getData() != null) {
                    results = new Uri[] { data.getData() };
                }
            }
            callback.onReceiveValue(results);
            return;
        }
        super.onActivityResult(requestCode, resultCode, data);
    }

    @Override
    protected void onSaveInstanceState(Bundle outState) {
        super.onSaveInstanceState(outState);
        if (webView != null) {
            webView.saveState(outState);
        }
    }

    @Override
    protected void onDestroy() {
        if (pendingFileCallback != null) {
            pendingFileCallback.onReceiveValue(null);
            pendingFileCallback = null;
        }
        updateExecutor.shutdownNow();
        liveExecutor.shutdownNow();
        if (webView != null) {
            webView.removeJavascriptInterface(BRIDGE_NAME);
            webView.destroy();
            webView = null;
        }
        super.onDestroy();
    }

    /** Live-match / post-match sync bridge: only ESPN soccer summary, roster, standings and Core stats HTTPS requests are allowed. */
    private static boolean isAllowedLiveUrl(String address) {
        try {
            URL url = new URL(address);
            if (!"https".equalsIgnoreCase(url.getProtocol())) return false;
            if ("site.web.api.espn.com".equalsIgnoreCase(url.getHost())) {
                String path = url.getPath();
                return path.startsWith("/apis/site/v2/sports/soccer/")
                        || path.startsWith("/apis/v2/sports/soccer/");
            }
            if ("sports.core.api.espn.com".equalsIgnoreCase(url.getHost())) {
                return url.getPath().startsWith("/v2/sports/soccer/");
            }
            if ("now.core.api.espn.com".equalsIgnoreCase(url.getHost())) {
                // 主队动态的原文阅读：仅允许按文章 ID 读取 ESPN 新闻正文 JSON。
                String path = url.getPath();
                return path.startsWith("/v1/sports/news/") && path.matches("/v1/sports/news/[0-9]+");
            }
            return false;
        } catch (Exception error) {
            return false;
        }
    }

    private void deliverLiveFetch(final String token, final String payload) {
        final String script = "window.onNativeLiveFetch && window.onNativeLiveFetch("
                + JSONObject.quote(token == null ? "" : token) + ","
                + JSONObject.quote(payload == null ? "" : payload) + ");";
        runOnUiThread(new Runnable() {
            @Override
            public void run() {
                if (webView != null) webView.evaluateJavascript(script, null);
            }
        });
    }

    /** Called by the page's JavaScript bridge for a live-match refresh. Runs off the UI thread. */
    private void requestLiveFetch(final String address, final String token) {
        if (!isAllowedLiveUrl(address)) {
            deliverLiveFetch(token, "{\"__liveError\":\"只允许 ESPN 实时足球数据地址\"}");
            return;
        }
        liveExecutor.execute(new Runnable() {
            @Override
            public void run() {
                String payload;
                try {
                    byte[] bytes = downloadBytes(address, 2500000);
                    payload = new String(bytes, StandardCharsets.UTF_8);
                } catch (Exception error) {
                    JSONObject failure = new JSONObject();
                    try {
                        failure.put("__liveError", describeError(error));
                    } catch (Exception ignored) {
                        // Fall through with the generic message below.
                    }
                    payload = failure.optString("__liveError", "").isEmpty()
                            ? "{\"__liveError\":\"实时数据请求失败\"}" : failure.toString();
                }
                deliverLiveFetch(token, payload);
            }
        });
    }

    /**
     * Methods annotated with @JavascriptInterface run on a WebView bridge thread.
     * Only the local asset page is loaded. Network access is used solely by the
     * activity's own HTTPS snapshot updater; the WebView keeps network loads blocked.
     */
    static final class AndroidCalendarBridge {
        private final Activity activity;

        AndroidCalendarBridge(Activity activity) {
            this.activity = activity;
        }

        @JavascriptInterface
        public void saveIcs(String requestedName, String content) {
            String safeName = safeIcsName(requestedName);
            try {
                saveToDownloads(activity.getContentResolver(), safeName,
                        content == null ? "" : content);
                showToast("已保存到「下载/MatchdaySiu」。请在文件管理中打开 .ics 导入日历。");
            } catch (Exception error) {
                String detail = error.getMessage();
                if (detail == null || detail.trim().isEmpty()) {
                    detail = error.getClass().getSimpleName();
                }
                showToast("保存日历失败：" + detail);
            }
        }

        @JavascriptInterface
        public String getUpdatedSnapshot() {
            try {
                return ((MainActivity) activity).getUpdatedSnapshotJson();
            } catch (Exception error) {
                return "";
            }
        }

        @JavascriptInterface
        public String getAutoUpdateFlash() {
            try {
                return ((MainActivity) activity).getAutoUpdateFlashJson();
            } catch (Exception error) {
                return "";
            }
        }

        @JavascriptInterface
        public void checkForUpdates() {
            try {
                ((MainActivity) activity).requestUpdateCheck(true);
            } catch (Exception ignored) {
                // The WebView status text is updated by the activity on failure.
            }
        }

        @JavascriptInterface
        public void fetchLive(String address, String token) {
            try {
                ((MainActivity) activity).requestLiveFetch(address, token);
            } catch (Exception error) {
                ((MainActivity) activity).deliverLiveFetch(token,
                        "{\"__liveError\":\"实时数据请求失败\"}");
            }
        }

        private void showToast(final String message) {
            activity.runOnUiThread(new Runnable() {
                @Override
                public void run() {
                    Toast.makeText(activity.getApplicationContext(), message, Toast.LENGTH_LONG).show();
                }
            });
        }

        private static String safeIcsName(String requested) {
            String name = requested == null ? "" : requested;
            int slash = Math.max(name.lastIndexOf('/'), name.lastIndexOf('\\'));
            if (slash >= 0) {
                name = name.substring(slash + 1);
            }
            name = name.replace("\u0000", "").replaceAll("[\\\\/:*?\"<>|\\p{Cntrl}]", "_").trim();
            if (name.isEmpty() || name.length() > 120) {
                name = "matchdaysiu.ics";
            }
            if (!name.toLowerCase(Locale.ROOT).endsWith(".ics")) {
                name = name + ".ics";
            }
            return name;
        }

        /** Requires Android 10 (API 29) or newer; no storage permission is needed. */
        private static void saveToDownloads(ContentResolver resolver, String name, String content)
                throws IOException {
            ContentValues values = new ContentValues();
            values.put(MediaStore.MediaColumns.DISPLAY_NAME, name);
            values.put(MediaStore.MediaColumns.MIME_TYPE, "text/calendar");
            values.put(MediaStore.MediaColumns.RELATIVE_PATH,
                    Environment.DIRECTORY_DOWNLOADS + "/MatchdaySiu");
            values.put(MediaStore.MediaColumns.IS_PENDING, 1);

            Uri uri = null;
            try {
                uri = resolver.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values);
                if (uri == null) {
                    throw new IOException("无法在下载目录创建文件");
                }
                try (OutputStream out = resolver.openOutputStream(uri)) {
                    if (out == null) {
                        throw new IOException("无法打开下载文件");
                    }
                    out.write(content.getBytes(StandardCharsets.UTF_8));
                    out.flush();
                }
                ContentValues done = new ContentValues();
                done.put(MediaStore.MediaColumns.IS_PENDING, 0);
                resolver.update(uri, done, null, null);
            } catch (Exception error) {
                if (uri != null) {
                    try {
                        resolver.delete(uri, null, null);
                    } catch (Exception ignored) {
                        // Best effort cleanup of a pending MediaStore entry.
                    }
                }
                if (error instanceof IOException) {
                    throw (IOException) error;
                }
                throw new IOException("写入下载目录出错", error);
            }
        }
    }
}
