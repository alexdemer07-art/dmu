package ru.demerdxbx.dmu;

import android.app.Activity;
import android.os.Bundle;
import android.view.View;
import android.webkit.CookieManager;
import android.webkit.WebChromeClient;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;

/**
 * Тонкая оболочка вокруг music.demerdxbx.ru.
 *
 * Пароля внутри нет и быть не должно: APK — это zip, строку из него достанет
 * любая утилита. Вход один раз, дальше живёт cookie-сессия в приватном
 * хранилище приложения (allowBackup=false — она не уезжает в бэкапы).
 */
public class MainActivity extends Activity {
    private static final String HOME = "https://music.demerdxbx.ru";

    private WebView web;

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);

        web = new WebView(this);
        WebSettings settings = web.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        // Без этого браузер ждёт касания для каждого звука: превью и подмена на
        // полный трек в вебе начинаются сами, по клику по строке.
        settings.setMediaPlaybackRequiresUserGesture(false);
        settings.setLoadWithOverviewMode(true);
        settings.setUseWideViewPort(true);

        // Всё внутри одного окна: уход в системный браузер теряет плеер.
        web.setWebViewClient(new WebViewClient());
        web.setWebChromeClient(new WebChromeClient());
        web.setBackgroundColor(0xFF0E1014);

        CookieManager cookies = CookieManager.getInstance();
        cookies.setAcceptCookie(true);
        cookies.setAcceptThirdPartyCookies(web, true);

        setContentView(web);
        if (state == null) {
            web.loadUrl(HOME);
        } else {
            web.restoreState(state);
        }
    }

    @Override
    protected void onSaveInstanceState(Bundle state) {
        super.onSaveInstanceState(state);
        web.saveState(state);
    }

    @Override
    public void onBackPressed() {
        // «Назад» — это шаг по истории сайта, а не выход из приложения.
        if (web != null && web.canGoBack()) {
            web.goBack();
            return;
        }
        super.onBackPressed();
    }

    @Override
    protected void onPause() {
        super.onPause();
        CookieManager.getInstance().flush();
    }
}
