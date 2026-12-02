/**
 * FaceAccess Desktop v4.1 — Нативное C++17 приложение с современным плавным UI (`cpp_app/src/main.cpp`).
 * ======================================================================================================
 *
 * Особенности новой версии:
 * - Современный тёмный/светлый дизайн (как на референсе: кастомная шапка, узкая левая панель с
 *   иконками страниц, плавные скруглённые карточки, синяя акцентная обводка выбранной строки,
 *   цветные теги и точки статуса) с двойной буферизацией GDI+ (ноль мерцания, сглаживание!).
 * - Навигация ПО СТРАНИЦАМ прямо внутри одного нативного окна (БЕЗ открытия браузера и сайта!):
 *     [1] Главная / Живая камера FaceID (видеопоток, рамки, распознавание, быстрое добавление)
 *     [2] База людей (список карточек, добавление с веб-камеры или из файла, вкл/выкл, удаление)
 *     [3] Журнал посещений (фильтры, задержки/статусы, экспорт в Excel CSV)
 *     [4] Настройки (Тёмная/Светлая тема, камера, порог ML, авто-установка Python-зависимостей, лог)
 * - Прямая связь с `cpp_app/scripts/ml_worker.py` через stdin/stdout JSON-поток (никаких портов).
 */

#include <algorithm>
#include <atomic>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <iterator>
#include <memory>
#include <mutex>
#include <string>
#include <thread>
#include <unordered_map>
#include <vector>

#include "config_store.hpp"
#include "json_mini.hpp"
#include "python_bridge.hpp"
#include "theme.hpp"

#ifdef _WIN32

#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#include <windowsx.h>
#include <objidl.h>
#include <ole2.h>
#include <gdiplus.h>
#include <commdlg.h>
#include <dwmapi.h>
#include <shellapi.h>

#ifndef WM_DPICHANGED
#define WM_DPICHANGED 0x02E0
#endif

namespace {

using namespace faceaccess;

constexpr UINT WM_APP_WORKER_EVENT = WM_APP + 10;
constexpr UINT_PTR TIMER_TOAST_ID = 1;

void enable_high_dpi_awareness() {
    // 1. Per-Monitor V2 (Windows 10 1703+ / Windows 11): полностью отключает мыльное растягивание DWM на 2K/4K 125%–200%!
    if (HMODULE u32 = GetModuleHandleW(L"user32.dll")) {
        using SetDpiCtxFn = BOOL(WINAPI*)(void*);
        if (auto fn = reinterpret_cast<SetDpiCtxFn>(GetProcAddress(u32, "SetProcessDpiAwarenessContext"))) {
            if (fn(reinterpret_cast<void*>(static_cast<intptr_t>(-4)))) return;  // PER_MONITOR_AWARE_V2
            if (fn(reinterpret_cast<void*>(static_cast<intptr_t>(-3)))) return;  // PER_MONITOR_AWARE
        }
    }
    // 2. Fallback: Windows 8.1+ Shcore Per-Monitor DPI Aware
    if (HMODULE shcore = LoadLibraryW(L"shcore.dll")) {
        using SetDpiAwareFn = HRESULT(WINAPI*)(int);
        if (auto fn = reinterpret_cast<SetDpiAwareFn>(GetProcAddress(shcore, "SetProcessDpiAwareness"))) {
            fn(2);
            FreeLibrary(shcore);
            return;
        }
        FreeLibrary(shcore);
    }
    // 3. Fallback: Vista+ System DPI Aware
    SetProcessDPIAware();
}

UINT query_window_dpi(HWND hwnd) {
    if (HMODULE u32 = GetModuleHandleW(L"user32.dll")) {
        if (hwnd) {
            using GetDpiForWinFn = UINT(WINAPI*)(HWND);
            if (auto fn = reinterpret_cast<GetDpiForWinFn>(GetProcAddress(u32, "GetDpiForWindow"))) {
                const UINT d = fn(hwnd);
                if (d >= 72 && d <= 480) return d;
            }
        }
        using GetDpiForSysFn = UINT(WINAPI*)();
        if (auto fn = reinterpret_cast<GetDpiForSysFn>(GetProcAddress(u32, "GetDpiForSystem"))) {
            const UINT d = fn();
            if (d >= 72 && d <= 480) return d;
        }
    }
    HDC hdc = GetDC(hwnd);
    const UINT dpi = hdc ? static_cast<UINT>(GetDeviceCaps(hdc, LOGPIXELSX)) : 96u;
    if (hdc) ReleaseDC(hwnd, hdc);
    return (dpi >= 72 && dpi <= 480) ? dpi : 96u;
}

enum class PageId : int {
    Home = 0,
    People = 1,
    Journal = 2,
    Settings = 3,
};

struct PersonItem {
    int id = 0;
    std::string name;
    std::string group;
    bool active = true;
    int photo_count = 0;
    std::string photo_path;
    std::string added_at;
    std::string last_seen;
    bool is_inside = false;
    std::string last_action;
};

struct JournalItem {
    int id = 0;
    std::string name;
    std::string group;
    std::string date;
    std::string time;
    std::string status;
    int confidence_pct = 0;
    int latency_ms = 0;
    std::string camera_id;
    std::string photo_path;
};

struct HitZone {
    Gdiplus::RectF rect;
    std::string action;
    int payload = 0;
};

struct AppState {
    HWND hwnd = nullptr;
    UINT dpi = 96;
    float dpi_scale = 1.0f;
    std::filesystem::path project_root;
    std::filesystem::path ini_path;
    AppConfig cfg;
    ThemePalette pal = get_theme_palette(ThemeMode::Dark);
    std::unique_ptr<PythonBridge> bridge;

    PageId page = PageId::Home;
    int selected_person_id = -1;
    int selected_journal_id = -1;
    int journal_filter = 0;  // 0=Все, 1=Зашли, 2=Ушли, 3=Неизвестные
    int scroll_people = 0;
    int scroll_journal = 0;

    // Состояние Python ML-воркера
    bool worker_ready = false;
    bool cv2_ok = false;
    bool ml_ok = false;
    bool camera_running = false;
    bool installing_deps = false;
    std::string python_version;
    std::string python_exe;
    std::string ml_module = "none";
    int people_count = 0;
    int inside_count = 0;
    int today_visits = 0;
    int live_faces = 0;
    int live_latency_ms = 0;
    int live_confidence = 0;
    std::string live_matched_name;

    std::vector<PersonItem> people;
    std::vector<JournalItem> journal;
    std::vector<std::string> logs;

    // Последний живой BMP-кадр с камеры в памяти (без блокировок диска)
    std::vector<uint8_t> live_bmp;

    // Кэш миниатюр фото людей и снимков из журнала (96×96 ARGB, без блокировок файлов)
    std::unordered_map<std::string, std::unique_ptr<Gdiplus::Bitmap>> thumb_cache;

    // Всплывающее уведомление (toast)
    std::string toast_text;
    std::string toast_kind = "info";
    bool toast_visible = false;

    // Интерактивные кликабельные зоны текущего кадра
    std::vector<HitZone> hits;
    std::string hovered_action;
    int hovered_payload = 0;
    bool tracking_mouse = false;
};

// --- Вспомогательные функции конвертации и цвета ---

std::wstring utf8_to_wide(const std::string& utf8) {
    if (utf8.empty()) return L"";
    const int size = MultiByteToWideChar(CP_UTF8, 0, utf8.c_str(), -1, nullptr, 0);
    if (size <= 1) return L"";
    std::wstring out(static_cast<size_t>(size - 1), L'\0');
    MultiByteToWideChar(CP_UTF8, 0, utf8.c_str(), -1, out.data(), size);
    return out;
}

std::string wide_to_utf8(const std::wstring& wide) {
    if (wide.empty()) return "";
    const int size = WideCharToMultiByte(CP_UTF8, 0, wide.c_str(), -1, nullptr, 0, nullptr, nullptr);
    if (size <= 1) return "";
    std::string out(static_cast<size_t>(size - 1), '\0');
    WideCharToMultiByte(CP_UTF8, 0, wide.c_str(), -1, out.data(), size, nullptr, nullptr);
    return out;
}

Gdiplus::Color gp_color(RgbColor c, BYTE alpha = 255) {
    return Gdiplus::Color(alpha, c.r, c.g, c.b);
}

std::wstring get_initials_wide(const std::string& name_utf8) {
    std::wstring w = utf8_to_wide(name_utf8);
    std::wstring res;
    bool take = true;
    for (wchar_t ch : w) {
        if (ch == L' ' || ch == L'\t') {
            take = true;
        } else if (take) {
            res.push_back(ch);
            take = false;
            if (res.size() >= 2) break;
        }
    }
    return res.empty() ? L"?" : res;
}

Gdiplus::Color avatar_color_for(const std::string& name) {
    static const RgbColor kPalette[] = {
        {72, 126, 240},
        {99, 102, 241},
        {16, 185, 129},
        {14, 165, 233},
        {59, 130, 246},
        {100, 116, 139},
    };
    size_t h = 0;
    for (unsigned char c : name) h = h * 31 + c;
    return gp_color(kPalette[h % 6]);
}

std::string format_ru_date(const std::string& iso) {
    if (iso.size() >= 10 && iso[4] == '-' && iso[7] == '-') {
        return iso.substr(8, 2) + "." + iso.substr(5, 2) + "." + iso.substr(0, 4);
    }
    return iso;
}

Gdiplus::Bitmap* get_or_load_thumbnail(AppState* st, const std::string& photo_path) {
    if (!st || photo_path.empty()) return nullptr;
    auto it = st->thumb_cache.find(photo_path);
    if (it != st->thumb_cache.end()) {
        return it->second.get();
    }

    // Не переполняем память при сотнях записей
    if (st->thumb_cache.size() > 240) {
        st->thumb_cache.clear();
    }

    std::ifstream in(std::filesystem::path(utf8_to_wide(photo_path)), std::ios::binary);
    if (!in.is_open()) {
        st->thumb_cache.emplace(photo_path, nullptr);
        return nullptr;
    }
    std::vector<uint8_t> bytes((std::istreambuf_iterator<char>(in)), std::istreambuf_iterator<char>());
    if (bytes.size() < 32) {
        st->thumb_cache.emplace(photo_path, nullptr);
        return nullptr;
    }

    HGLOBAL hMem = GlobalAlloc(GMEM_MOVEABLE, bytes.size());
    if (!hMem) return nullptr;
    if (void* ptr = GlobalLock(hMem)) {
        std::memcpy(ptr, bytes.data(), bytes.size());
        GlobalUnlock(hMem);
    } else {
        GlobalFree(hMem);
        return nullptr;
    }

    IStream* stream = nullptr;
    if (CreateStreamOnHGlobal(hMem, TRUE, &stream) != S_OK || !stream) {
        GlobalFree(hMem);
        return nullptr;
    }

    std::unique_ptr<Gdiplus::Bitmap> src(Gdiplus::Bitmap::FromStream(stream));
    stream->Release();

    if (!src || src->GetLastStatus() != Gdiplus::Ok || src->GetWidth() == 0 || src->GetHeight() == 0) {
        st->thumb_cache.emplace(photo_path, nullptr);
        return nullptr;
    }

    // Копируем в независимый чёткий квадратный 192x192 кроп (2x запас чёткости для 2K 150% и 4K 200%!)
    const int kThumbSize = 192;
    auto thumb = std::make_unique<Gdiplus::Bitmap>(kThumbSize, kThumbSize, PixelFormat32bppARGB);
    Gdiplus::Graphics tg(thumb.get());
    tg.SetInterpolationMode(Gdiplus::InterpolationModeHighQualityBicubic);
    tg.SetPixelOffsetMode(Gdiplus::PixelOffsetModeHighQuality);
    tg.SetSmoothingMode(Gdiplus::SmoothingModeHighQuality);
    tg.SetCompositingQuality(Gdiplus::CompositingQualityHighQuality);

    const UINT sw = src->GetWidth();
    const UINT sh = src->GetHeight();
    const UINT side = std::min(sw, sh);
    const INT sx = static_cast<INT>((sw - side) / 2);
    const INT sy = static_cast<INT>((sh - side) / 2);

    Gdiplus::ImageAttributes attrs;
    attrs.SetWrapMode(Gdiplus::WrapModeTileFlipXY);
    tg.DrawImage(
        src.get(),
        Gdiplus::Rect(0, 0, kThumbSize, kThumbSize),
        sx,
        sy,
        static_cast<INT>(side),
        static_cast<INT>(side),
        Gdiplus::UnitPixel,
        &attrs);

    Gdiplus::Bitmap* raw_ptr = thumb.get();
    st->thumb_cache.emplace(photo_path, std::move(thumb));
    return raw_ptr;
}

void push_log(AppState* st, const std::string& msg) {
    st->logs.push_back(msg);
    if (st->logs.size() > 60) {
        st->logs.erase(st->logs.begin());
    }
}

void show_toast(AppState* st, const std::string& text, const std::string& kind = "info") {
    st->toast_text = text;
    st->toast_kind = kind;
    st->toast_visible = true;
    if (st->hwnd) {
        KillTimer(st->hwnd, TIMER_TOAST_ID);
        SetTimer(st->hwnd, TIMER_TOAST_ID, 3800, nullptr);
        InvalidateRect(st->hwnd, nullptr, FALSE);
    }
}

void apply_window_dwm_style(HWND hwnd, bool dark) {
    const BOOL d = dark ? TRUE : FALSE;
    DwmSetWindowAttribute(hwnd, 20, &d, sizeof(d));  // DWMWA_USE_IMMERSIVE_DARK_MODE
    const DWORD corner_pref = 2;                     // DWMWCP_ROUND (Windows 11)
    DwmSetWindowAttribute(hwnd, 33, &corner_pref, sizeof(corner_pref));
}

// --- Примитивы сглаженной отрисовки GDI+ ---

void build_round_rect(Gdiplus::GraphicsPath& path, const Gdiplus::RectF& r, float radius) {
    const float d = std::min(radius * 2.0f, std::min(r.Width, r.Height));
    if (d <= 0.5f) {
        path.AddRectangle(r);
        return;
    }
    path.AddArc(r.X, r.Y, d, d, 180.0f, 90.0f);
    path.AddArc(r.X + r.Width - d, r.Y, d, d, 270.0f, 90.0f);
    path.AddArc(r.X + r.Width - d, r.Y + r.Height - d, d, d, 0.0f, 90.0f);
    path.AddArc(r.X, r.Y + r.Height - d, d, d, 90.0f, 90.0f);
    path.CloseFigure();
}

void fill_round_rect(Gdiplus::Graphics& g, const Gdiplus::RectF& r, float radius, Gdiplus::Color fill) {
    Gdiplus::GraphicsPath path;
    build_round_rect(path, r, radius);
    Gdiplus::SolidBrush br(fill);
    g.FillPath(&br, &path);
}

void stroke_round_rect(Gdiplus::Graphics& g, const Gdiplus::RectF& r, float radius, Gdiplus::Color stroke, float width = 1.0f) {
    Gdiplus::GraphicsPath path;
    build_round_rect(path, r, radius);
    Gdiplus::Pen pen(stroke, width);
    g.DrawPath(&pen, &path);
}

void draw_text(
    Gdiplus::Graphics& g,
    const std::wstring& text,
    const Gdiplus::RectF& rect,
    float size_px,
    Gdiplus::Color color,
    bool bold = false,
    Gdiplus::StringAlignment h_align = Gdiplus::StringAlignmentNear,
    Gdiplus::StringAlignment v_align = Gdiplus::StringAlignmentCenter,
    const wchar_t* family_name = L"Segoe UI") {
    Gdiplus::FontFamily ff(family_name);
    Gdiplus::Font font(&ff, size_px, bold ? Gdiplus::FontStyleBold : Gdiplus::FontStyleRegular, Gdiplus::UnitPixel);
    Gdiplus::SolidBrush br(color);
    Gdiplus::StringFormat fmt;
    fmt.SetAlignment(h_align);
    fmt.SetLineAlignment(v_align);
    fmt.SetTrimming(Gdiplus::StringTrimmingEllipsisCharacter);
    fmt.SetFormatFlags(Gdiplus::StringFormatFlagsNoWrap);
    g.DrawString(text.c_str(), -1, &font, rect, &fmt, &br);
}

void add_hit(AppState* st, const Gdiplus::RectF& r, const std::string& action, int payload = 0) {
    st->hits.push_back(HitZone{r, action, payload});
}

void draw_avatar_photo(
    Gdiplus::Graphics& g,
    AppState* st,
    const std::string& photo_path,
    const std::string& name,
    const Gdiplus::RectF& rect,
    float radius) {
    if (Gdiplus::Bitmap* bmp = get_or_load_thumbnail(st, photo_path)) {
        Gdiplus::GraphicsPath clip_path;
        build_round_rect(clip_path, rect, radius);
        const Gdiplus::GraphicsState saved = g.Save();
        g.SetClip(&clip_path, Gdiplus::CombineModeIntersect);
        g.SetInterpolationMode(Gdiplus::InterpolationModeHighQualityBicubic);
        g.SetPixelOffsetMode(Gdiplus::PixelOffsetModeHighQuality);
        Gdiplus::ImageAttributes attrs;
        attrs.SetWrapMode(Gdiplus::WrapModeTileFlipXY);
        const Gdiplus::PointF dest_pts[3] = {
            {rect.X, rect.Y},
            {rect.X + rect.Width, rect.Y},
            {rect.X, rect.Y + rect.Height},
        };
        g.DrawImage(
            bmp,
            dest_pts,
            3,
            0.0f,
            0.0f,
            static_cast<Gdiplus::REAL>(bmp->GetWidth()),
            static_cast<Gdiplus::REAL>(bmp->GetHeight()),
            Gdiplus::UnitPixel,
            &attrs);
        g.Restore(saved);
        stroke_round_rect(g, rect, radius, gp_color(st->pal.border), 1.0f);
        return;
    }

    fill_round_rect(g, rect, radius, avatar_color_for(name));
    draw_text(
        g,
        get_initials_wide(name),
        rect,
        rect.Width >= 42.0f ? 14.5f : 12.0f,
        Gdiplus::Color(255, 255, 255, 255),
        true,
        Gdiplus::StringAlignmentCenter);
}

bool is_hovered(const AppState* st, const std::string& action, int payload = 0) {
    return st->hovered_action == action && st->hovered_payload == payload;
}

void draw_button(
    Gdiplus::Graphics& g,
    AppState* st,
    const Gdiplus::RectF& r,
    const std::wstring& label,
    const std::string& action,
    int payload,
    bool primary = false,
    bool danger = false) {
    add_hit(st, r, action, payload);
    const bool hov = is_hovered(st, action, payload);

    Gdiplus::Color bg = gp_color(hov ? st->pal.card_hover : st->pal.card_bg);
    Gdiplus::Color fg = gp_color(st->pal.text_primary);
    Gdiplus::Color brd = gp_color(hov ? st->pal.border_active : st->pal.border);

    if (primary) {
        bg = gp_color(hov ? st->pal.accent_hover : st->pal.accent);
        fg = gp_color(st->pal.accent_text);
        brd = bg;
    } else if (danger) {
        bg = gp_color(st->pal.danger, hov ? 255 : 225);
        fg = Gdiplus::Color(255, 255, 255, 255);
        brd = bg;
    }

    fill_round_rect(g, r, 10.0f, bg);
    stroke_round_rect(g, r, 10.0f, brd, 1.0f);
    draw_text(g, label, r, 13.5f, fg, true, Gdiplus::StringAlignmentCenter, Gdiplus::StringAlignmentCenter);
}

// --- Векторные иконки (ноль квадратов вместо эмодзи!) ---

void draw_icon_shield(Gdiplus::Graphics& g, float cx, float cy, Gdiplus::Color col) {
    Gdiplus::PointF pts[5] = {
        {cx, cy - 10.0f},
        {cx + 9.0f, cy - 6.0f},
        {cx + 8.0f, cy + 3.5f},
        {cx, cy + 10.5f},
        {cx - 8.0f, cy + 3.5f},
    };
    Gdiplus::PointF full[6] = {pts[0], pts[1], pts[2], pts[3], pts[4], {cx - 9.0f, cy - 6.0f}};
    Gdiplus::SolidBrush br(col);
    g.FillPolygon(&br, full, 6);
}

void draw_icon_users(Gdiplus::Graphics& g, float cx, float cy, Gdiplus::Color col) {
    Gdiplus::SolidBrush br(col);
    g.FillEllipse(&br, cx - 4.0f, cy - 9.0f, 8.0f, 8.0f);
    Gdiplus::GraphicsPath body;
    body.AddArc(cx - 9.0f, cy + 1.0f, 18.0f, 14.0f, 180.0f, 180.0f);
    body.CloseFigure();
    g.FillPath(&br, &body);
}

void draw_icon_journal(Gdiplus::Graphics& g, float cx, float cy, Gdiplus::Color col) {
    Gdiplus::Pen pen(col, 2.0f);
    pen.SetStartCap(Gdiplus::LineCapRound);
    pen.SetEndCap(Gdiplus::LineCapRound);
    g.DrawRectangle(&pen, cx - 8.0f, cy - 8.0f, 16.0f, 16.0f);
    g.DrawLine(&pen, cx - 4.5f, cy - 3.0f, cx + 4.5f, cy - 3.0f);
    g.DrawLine(&pen, cx - 4.5f, cy + 1.0f, cx + 4.5f, cy + 1.0f);
    g.DrawLine(&pen, cx - 4.5f, cy + 5.0f, cx + 2.0f, cy + 5.0f);
}

void draw_icon_gear(Gdiplus::Graphics& g, float cx, float cy, Gdiplus::Color col) {
    Gdiplus::Pen pen(col, 2.2f);
    g.DrawEllipse(&pen, cx - 4.0f, cy - 4.0f, 8.0f, 8.0f);
    for (int i = 0; i < 8; ++i) {
        const float a = static_cast<float>(i) * 3.1415926f / 4.0f;
        g.DrawLine(&pen, cx + std::cos(a) * 5.8f, cy + std::sin(a) * 5.8f, cx + std::cos(a) * 9.5f, cy + std::sin(a) * 9.5f);
    }
}

void draw_icon_theme(Gdiplus::Graphics& g, float cx, float cy, bool is_dark, Gdiplus::Color col, Gdiplus::Color bg_col) {
    Gdiplus::Pen pen(col, 1.9f);
    if (is_dark) {
        // Солнце (переключить на светлую)
        g.DrawEllipse(&pen, cx - 4.5f, cy - 4.5f, 9.0f, 9.0f);
        for (int i = 0; i < 8; ++i) {
            const float a = static_cast<float>(i) * 3.1415926f / 4.0f;
            g.DrawLine(&pen, cx + std::cos(a) * 6.5f, cy + std::sin(a) * 6.5f, cx + std::cos(a) * 9.5f, cy + std::sin(a) * 9.5f);
        }
    } else {
        // Луна (переключить на тёмную)
        Gdiplus::SolidBrush br(col);
        g.FillEllipse(&br, cx - 7.5f, cy - 7.5f, 15.0f, 15.0f);
        Gdiplus::SolidBrush cut(bg_col);
        g.FillEllipse(&cut, cx - 2.0f, cy - 9.0f, 13.0f, 13.0f);
    }
}

// --- Чёткая HiDPI-отрисовка живого BMP-кадра камеры через GDI+ HighQualityBicubic ---

bool draw_bmp_in_rect(Gdiplus::Graphics& g, const std::vector<uint8_t>& bmp, const Gdiplus::RectF& target, float radius) {
    if (bmp.size() < sizeof(BITMAPFILEHEADER) + sizeof(BITMAPINFOHEADER)) return false;
    const auto* fh = reinterpret_cast<const BITMAPFILEHEADER*>(bmp.data());
    if (fh->bfType != 0x4D42) return false;
    const auto* ih = reinterpret_cast<const BITMAPINFOHEADER*>(bmp.data() + sizeof(BITMAPFILEHEADER));
    if (fh->bfOffBits >= bmp.size() || ih->biWidth <= 0 || ih->biHeight == 0) return false;

    const int src_w = ih->biWidth;
    const int src_h = std::abs(ih->biHeight);
    if (src_w <= 0 || src_h <= 0) return false;

    const size_t stride = ((static_cast<size_t>(src_w) * 3 + 3) / 4) * 4;
    if (fh->bfOffBits + stride * static_cast<size_t>(src_h) > bmp.size()) return false;

    Gdiplus::Bitmap frame_bmp(
        reinterpret_cast<const BITMAPINFO*>(ih),
        const_cast<uint8_t*>(bmp.data() + fh->bfOffBits));
    if (frame_bmp.GetLastStatus() != Gdiplus::Ok) return false;

    // Сохраняем исходные пропорции (aspect-fit) — камера никогда не растягивается и не сплющивается!
    const float scale = std::min(target.Width / static_cast<float>(src_w), target.Height / static_cast<float>(src_h));
    const float rw = std::max(1.0f, static_cast<float>(src_w) * scale);
    const float rh = std::max(1.0f, static_cast<float>(src_h) * scale);
    const Gdiplus::RectF dst{
        target.X + (target.Width - rw) * 0.5f,
        target.Y + (target.Height - rh) * 0.5f,
        rw,
        rh,
    };

    Gdiplus::GraphicsPath clip_path;
    build_round_rect(clip_path, target, radius);
    const Gdiplus::GraphicsState saved = g.Save();
    g.SetClip(&clip_path, Gdiplus::CombineModeIntersect);
    g.SetInterpolationMode(Gdiplus::InterpolationModeHighQualityBicubic);
    g.SetPixelOffsetMode(Gdiplus::PixelOffsetModeHighQuality);
    Gdiplus::ImageAttributes attrs;
    attrs.SetWrapMode(Gdiplus::WrapModeTileFlipXY);
    const Gdiplus::PointF dest_pts[3] = {
        {dst.X, dst.Y},
        {dst.X + dst.Width, dst.Y},
        {dst.X, dst.Y + dst.Height},
    };
    g.DrawImage(
        &frame_bmp,
        dest_pts,
        3,
        0.0f,
        0.0f,
        static_cast<Gdiplus::REAL>(src_w),
        static_cast<Gdiplus::REAL>(src_h),
        Gdiplus::UnitPixel,
        &attrs);
    g.Restore(saved);
    return true;
}

// --- Нативный HiDPI-диалог ввода «Имя и Группа» (поддерживает русскую раскладку и 150%/200% DPI!) ---

struct PersonDialogData {
    std::wstring title;
    std::wstring name;
    std::wstring group = L"10 класс";
    float dpi_scale = 1.0f;
    bool accepted = false;
    HWND edit_name = nullptr;
    HWND edit_group = nullptr;
    HFONT font = nullptr;
};

LRESULT CALLBACK person_dialog_proc(HWND hwnd, UINT msg, WPARAM wParam, LPARAM lParam) {
    auto* data = reinterpret_cast<PersonDialogData*>(GetWindowLongPtrW(hwnd, GWLP_USERDATA));
    switch (msg) {
        case WM_CREATE: {
            auto* cs = reinterpret_cast<CREATESTRUCTW*>(lParam);
            data = static_cast<PersonDialogData*>(cs->lpCreateParams);
            SetWindowLongPtrW(hwnd, GWLP_USERDATA, reinterpret_cast<LONG_PTR>(data));

            const float s = data->dpi_scale;
            auto sc = [s](float v) { return scale_dip_px(v, s); };

            data->font = CreateFontW(-sc(15.0f), 0, 0, 0, FW_NORMAL, FALSE, FALSE, FALSE, DEFAULT_CHARSET, 0, 0, CLEARTYPE_QUALITY, 0, L"Segoe UI");
            HWND l1 = CreateWindowW(L"STATIC", L"Имя и фамилия:", WS_CHILD | WS_VISIBLE, sc(20), sc(18), sc(340), sc(20), hwnd, nullptr, cs->hInstance, nullptr);
            data->edit_name = CreateWindowExW(WS_EX_CLIENTEDGE, L"EDIT", L"", WS_CHILD | WS_VISIBLE | WS_TABSTOP | ES_AUTOHSCROLL, sc(20), sc(42), sc(340), sc(28), hwnd, reinterpret_cast<HMENU>(201), cs->hInstance, nullptr);

            HWND l2 = CreateWindowW(L"STATIC", L"Группа / Класс / Отдел:", WS_CHILD | WS_VISIBLE, sc(20), sc(82), sc(340), sc(20), hwnd, nullptr, cs->hInstance, nullptr);
            data->edit_group = CreateWindowExW(WS_EX_CLIENTEDGE, L"EDIT", data->group.c_str(), WS_CHILD | WS_VISIBLE | WS_TABSTOP | ES_AUTOHSCROLL, sc(20), sc(106), sc(340), sc(28), hwnd, reinterpret_cast<HMENU>(202), cs->hInstance, nullptr);

            HWND btn_ok = CreateWindowW(L"BUTTON", L"Добавить", WS_CHILD | WS_VISIBLE | WS_TABSTOP | BS_DEFPUSHBUTTON, sc(180), sc(152), sc(95), sc(32), hwnd, reinterpret_cast<HMENU>(IDOK), cs->hInstance, nullptr);
            HWND btn_cancel = CreateWindowW(L"BUTTON", L"Отмена", WS_CHILD | WS_VISIBLE | WS_TABSTOP, sc(285), sc(152), sc(75), sc(32), hwnd, reinterpret_cast<HMENU>(IDCANCEL), cs->hInstance, nullptr);

            for (HWND h : {l1, data->edit_name, l2, data->edit_group, btn_ok, btn_cancel}) {
                SendMessageW(h, WM_SETFONT, reinterpret_cast<WPARAM>(data->font), TRUE);
            }
            SetFocus(data->edit_name);
            return 0;
        }
        case WM_COMMAND: {
            const int id = LOWORD(wParam);
            if (id == IDOK) {
                wchar_t buf1[256]{};
                wchar_t buf2[256]{};
                GetWindowTextW(data->edit_name, buf1, 255);
                GetWindowTextW(data->edit_group, buf2, 255);
                data->name = buf1;
                data->group = buf2;
                data->accepted = !data->name.empty();
                DestroyWindow(hwnd);
                return 0;
            }
            if (id == IDCANCEL) {
                data->accepted = false;
                DestroyWindow(hwnd);
                return 0;
            }
            break;
        }
        case WM_CLOSE:
            DestroyWindow(hwnd);
            return 0;
        case WM_DESTROY:
            if (data && data->font) DeleteObject(data->font);
            return 0;
    }
    return DefWindowProcW(hwnd, msg, wParam, lParam);
}

bool prompt_person_details(HWND parent, float dpi_scale, const std::wstring& title, std::string& out_name, std::string& out_group) {
    static bool registered = false;
    HINSTANCE hInst = GetModuleHandleW(nullptr);
    if (!registered) {
        WNDCLASSEXW wc{};
        wc.cbSize = sizeof(wc);
        wc.lpfnWndProc = person_dialog_proc;
        wc.hInstance = hInst;
        wc.hbrBackground = reinterpret_cast<HBRUSH>(COLOR_WINDOW + 1);
        wc.hCursor = LoadCursorW(nullptr, IDC_ARROW);
        wc.lpszClassName = L"FaceAccessAddPersonDialog";
        RegisterClassExW(&wc);
        registered = true;
    }

    PersonDialogData data;
    data.title = title;
    data.dpi_scale = dpi_scale;

    RECT pr{};
    GetWindowRect(parent, &pr);
    const int dlg_w = scale_dip_px(396.0f, dpi_scale);
    const int dlg_h = scale_dip_px(236.0f, dpi_scale);
    const int x = pr.left + (pr.right - pr.left - dlg_w) / 2;
    const int y = pr.top + (pr.bottom - pr.top - dlg_h) / 2;

    EnableWindow(parent, FALSE);
    HWND dlg = CreateWindowExW(
        WS_EX_DLGMODALFRAME,
        L"FaceAccessAddPersonDialog",
        title.c_str(),
        WS_POPUP | WS_CAPTION | WS_SYSMENU | WS_VISIBLE,
        x,
        y,
        dlg_w,
        dlg_h,
        parent,
        nullptr,
        hInst,
        &data);

    MSG msg{};
    while (IsWindow(dlg) && GetMessageW(&msg, nullptr, 0, 0) > 0) {
        if (msg.message == WM_KEYDOWN && msg.wParam == VK_ESCAPE) {
            DestroyWindow(dlg);
            continue;
        }
        if (msg.message == WM_KEYDOWN && msg.wParam == VK_RETURN) {
            SendMessageW(dlg, WM_COMMAND, IDOK, 0);
            continue;
        }
        if (!IsDialogMessageW(dlg, &msg)) {
            TranslateMessage(&msg);
            DispatchMessageW(&msg);
        }
    }

    EnableWindow(parent, TRUE);
    SetForegroundWindow(parent);

    if (data.accepted) {
        out_name = wide_to_utf8(data.name);
        out_group = wide_to_utf8(data.group);
        if (out_group.empty()) out_group = "10 класс";
        return true;
    }
    return false;
}

std::string pick_image_file(HWND owner) {
    wchar_t file_buf[MAX_PATH]{};
    OPENFILENAMEW ofn{};
    ofn.lStructSize = sizeof(ofn);
    ofn.hwndOwner = owner;
    ofn.lpstrFilter = L"Изображения (*.jpg;*.jpeg;*.png;*.bmp)\0*.jpg;*.jpeg;*.png;*.bmp\0Все файлы (*.*)\0*.*\0";
    ofn.lpstrFile = file_buf;
    ofn.nMaxFile = MAX_PATH;
    ofn.Flags = OFN_FILEMUSTEXIST | OFN_PATHMUSTEXIST;
    if (GetOpenFileNameW(&ofn)) {
        return wide_to_utf8(file_buf);
    }
    return "";
}

// --- Отрисовка всех 4 страниц в стиле INCY ---

void render_page_home(Gdiplus::Graphics& g, AppState* st, float x, float y, float w, float h) {
    draw_text(g, L"ГЛАВНАЯ  ·  FACEID КАМЕРА", {x, y, w, 22}, 11.5f, gp_color(st->pal.text_muted), true);

    // Внешняя скруглённая карточка (как «ODA VPN» на референсе!)
    const Gdiplus::RectF shell{x, y + 28, w, h - 28};
    fill_round_rect(g, shell, 16.0f, gp_color(st->pal.card_bg));
    stroke_round_rect(g, shell, 16.0f, gp_color(st->pal.border), 1.0f);

    // Шапка карточки
    draw_text(g, L"FaceAccess Live", {shell.X + 22, shell.Y + 14, 240, 24}, 17.0f, gp_color(st->pal.text_primary), true);
    const std::wstring sub = st->camera_running
                                 ? L"Веб-камера активна · " + std::to_wstring(st->live_latency_ms) + L" мс"
                                 : (st->worker_ready ? L"Python ML готов к запуску камеры" : L"Подключение Python ML...");
    draw_text(g, sub, {shell.X + 22, shell.Y + 38, 360, 18}, 12.0f, gp_color(st->pal.text_muted), false);

    // Бейдж количества людей справа (как синий бейдж «42» на референсе)
    const Gdiplus::RectF count_pill{shell.X + shell.Width - 190, shell.Y + 18, 56, 26};
    fill_round_rect(g, count_pill, 13.0f, gp_color(st->pal.accent, 42));
    draw_text(g, std::to_wstring(st->people_count), count_pill, 13.0f, gp_color(st->pal.tag_blue), true, Gdiplus::StringAlignmentCenter);

    draw_button(g, st, {shell.X + shell.Width - 124, shell.Y + 16, 102, 30}, L"Обновить", "refresh_all", 0);

    // Полоса статуса (как тонкая полоска прогресса на референсе)
    const float bar_y = shell.Y + 68;
    const std::wstring kpi_left =
        L"В базе: " + std::to_wstring(st->people_count) +
        L"  |  Внутри: " + std::to_wstring(st->inside_count) +
        L"  |  Событий сегодня: " + std::to_wstring(st->today_visits);
    draw_text(g, kpi_left, {shell.X + 22, bar_y, 380, 18}, 12.0f, gp_color(st->pal.text_muted), false);
    const Gdiplus::RectF line_bg{shell.X + 408, bar_y + 7, std::max(60.0f, shell.Width - 518), 4.0f};
    fill_round_rect(g, line_bg, 2.0f, gp_color(st->pal.border));
    if (st->worker_ready) {
        const float fill_w = st->camera_running ? line_bg.Width : line_bg.Width * 0.45f;
        fill_round_rect(g, {line_bg.X, line_bg.Y, fill_w, 4.0f}, 2.0f, gp_color(st->camera_running ? st->pal.success : st->pal.accent));
    }
    const std::wstring kpi_right = st->cv2_ok ? L"OpenCV OK" : L"Нет OpenCV";
    draw_text(g, kpi_right, {shell.X + shell.Width - 102, bar_y, 82, 18}, 11.5f, gp_color(st->cv2_ok ? st->pal.success : st->pal.warning), true, Gdiplus::StringAlignmentFar);

    // Две колонки внутри главной карточки: слева Живая Камера, справа Последние проходы
    const float inner_y = shell.Y + 98;
    const float inner_h = shell.Height - 170;
    const float left_w = std::max(360.0f, shell.Width * 0.58f);
    const float right_x = shell.X + 22 + left_w + 18;
    const float right_w = std::max(220.0f, shell.Width - left_w - 62);

    // Левая область: видеопоток камеры
    const Gdiplus::RectF cam_rect{shell.X + 22, inner_y, left_w, std::max(220.0f, inner_h)};
    fill_round_rect(g, cam_rect, 14.0f, gp_color(st->pal.log_bg));
    stroke_round_rect(g, cam_rect, 14.0f, gp_color(st->camera_running ? st->pal.border_active : st->pal.border), st->camera_running ? 1.5f : 1.0f);

    if (st->camera_running && !st->live_bmp.empty()) {
        draw_bmp_in_rect(g, st->live_bmp, cam_rect, 14.0f);
        stroke_round_rect(g, cam_rect, 14.0f, gp_color(st->pal.border_active), 1.5f);
    } else {
        // Аккуратная векторная рамка FaceID по центру пока камера выключена
        const float cx = cam_rect.X + cam_rect.Width * 0.5f;
        const float cy = cam_rect.Y + cam_rect.Height * 0.44f;
        Gdiplus::Pen reticle(gp_color(st->pal.accent, 180), 2.2f);
        const float s = 34.0f;
        const float arm = 12.0f;
        g.DrawLine(&reticle, cx - s, cy - s, cx - s + arm, cy - s);
        g.DrawLine(&reticle, cx - s, cy - s, cx - s, cy - s + arm);
        g.DrawLine(&reticle, cx + s, cy - s, cx + s - arm, cy - s);
        g.DrawLine(&reticle, cx + s, cy - s, cx + s, cy - s + arm);
        g.DrawLine(&reticle, cx - s, cy + s, cx - s + arm, cy + s);
        g.DrawLine(&reticle, cx - s, cy + s, cx - s, cy + s - arm);
        g.DrawLine(&reticle, cx + s, cy + s, cx + s - arm, cy + s);
        g.DrawLine(&reticle, cx + s, cy + s, cx + s, cy + s - arm);
        g.DrawEllipse(&reticle, cx - 14.0f, cy - 18.0f, 28.0f, 34.0f);

        const std::wstring hint = st->cv2_ok
                                      ? L"Нажмите «Запустить камеру» для распознавания лиц"
                                      : L"Установите OpenCV в разделе «Настройки» для запуска камеры";
        draw_text(g, hint, {cam_rect.X + 20, cy + 48, cam_rect.Width - 40, 24}, 13.0f, gp_color(st->pal.text_muted), false, Gdiplus::StringAlignmentCenter);
    }

    // Правая область: мини-лента последних событий в стиле строк INCY
    draw_text(g, L"ПОСЛЕДНИЕ ПРОХОДЫ", {right_x, inner_y, right_w, 20}, 11.0f, gp_color(st->pal.text_muted), true);
    float ry = inner_y + 26;
    if (st->journal.empty()) {
        const Gdiplus::RectF empty_r{right_x, ry, right_w, 84};
        fill_round_rect(g, empty_r, 12.0f, gp_color(st->pal.window_bg));
        stroke_round_rect(g, empty_r, 12.0f, gp_color(st->pal.border));
        draw_text(g, L"Пока нет событий.\nЗапустите камеру или добавьте людей.", empty_r, 12.5f, gp_color(st->pal.text_muted), false, Gdiplus::StringAlignmentCenter);
    } else {
        const size_t max_rows = std::min<size_t>(st->journal.size(), 5);
        for (size_t i = 0; i < max_rows; ++i) {
            if (ry + 60 > cam_rect.Y + cam_rect.Height) break;
            const auto& item = st->journal[i];
            const Gdiplus::RectF row{right_x, ry, right_w, 58};
            fill_round_rect(g, row, 11.0f, gp_color(i == 0 ? st->pal.card_selected : st->pal.window_bg));
            stroke_round_rect(g, row, 11.0f, gp_color(i == 0 ? st->pal.border_active : st->pal.border), i == 0 ? 1.3f : 1.0f);

            draw_avatar_photo(g, st, item.photo_path, item.name, {row.X + 10, row.Y + 10, 38, 38}, 9.0f);

            const bool is_unknown = (item.status == "Неизвестный");
            const bool is_exit = (item.status == "Ушёл");
            draw_text(g, utf8_to_wide(item.name), {row.X + 56, row.Y + 9, row.Width - 118, 20}, 13.0f, gp_color(st->pal.text_primary), true);
            const std::string sub_prefix = is_unknown
                                               ? ("Неизвестный · " + item.time)
                                               : (is_exit ? ("Ушёл в " + item.time) : ("Зашёл в " + item.time));
            const std::string sub_line = sub_prefix + "  ·  " + item.group;
            const RgbColor sub_col = is_unknown ? st->pal.danger : (is_exit ? st->pal.tag_amber : st->pal.tag_green);
            draw_text(g, utf8_to_wide(sub_line), {row.X + 56, row.Y + 31, row.Width - 118, 17}, 11.0f, gp_color(sub_col), false);

            const RgbColor dot_col = is_unknown ? st->pal.danger : (is_exit ? st->pal.warning : st->pal.success);
            Gdiplus::SolidBrush dot_br(gp_color(dot_col));
            g.FillEllipse(&dot_br, row.X + row.Width - 58, row.Y + 25, 7.0f, 7.0f);
            draw_text(g, !is_unknown ? (std::to_wstring(item.confidence_pct) + L"%") : L"n/a", {row.X + row.Width - 48, row.Y + 18, 42, 20}, 11.5f, gp_color(st->pal.text_muted), false);
            ry += 65;
        }
    }

    // Нижняя панель кнопок управления
    const float btn_y = shell.Y + shell.Height - 54;
    if (st->camera_running) {
        draw_button(g, st, {shell.X + 22, btn_y, 178, 38}, L"Остановить камеру", "stop_camera", 0, false, true);
    } else {
        draw_button(g, st, {shell.X + 22, btn_y, 178, 38}, L"Запустить камеру", "start_camera", 0, true, false);
    }
    draw_button(g, st, {shell.X + 212, btn_y, 162, 38}, L"Распознать кадр", "snap_recognize", 0);
    draw_button(g, st, {shell.X + 386, btn_y, 186, 38}, L"+ Сфотать в базу", "add_person_camera", 0);
}

void render_page_people(Gdiplus::Graphics& g, AppState* st, float x, float y, float w, float h) {
    draw_text(g, L"БАЗА ЛЮДЕЙ  ·  ЭТАЛОНЫ FACEID", {x, y, 360, 22}, 11.5f, gp_color(st->pal.text_muted), true);

    const Gdiplus::RectF shell{x, y + 28, w, h - 28};
    fill_round_rect(g, shell, 16.0f, gp_color(st->pal.card_bg));
    stroke_round_rect(g, shell, 16.0f, gp_color(st->pal.border), 1.0f);

    draw_text(g, L"Сотрудники и ученики", {shell.X + 22, shell.Y + 16, 260, 24}, 17.0f, gp_color(st->pal.text_primary), true);
    const Gdiplus::RectF badge{shell.X + 235, shell.Y + 16, 44, 24};
    fill_round_rect(g, badge, 12.0f, gp_color(st->pal.accent, 42));
    draw_text(g, std::to_wstring(st->people.size()), badge, 12.5f, gp_color(st->pal.tag_blue), true, Gdiplus::StringAlignmentCenter);

    draw_button(g, st, {shell.X + shell.Width - 366, shell.Y + 14, 170, 34}, L"+ Сфотать с камеры", "add_person_camera", 0, true);
    draw_button(g, st, {shell.X + shell.Width - 186, shell.Y + 14, 164, 34}, L"+ Из файла фото", "add_person_file", 0);

    const float list_top = shell.Y + 64;
    const float list_h = shell.Height - 80;

    if (st->people.empty()) {
        const Gdiplus::RectF empty_r{shell.X + 22, list_top + 12, shell.Width - 44, 120};
        fill_round_rect(g, empty_r, 12.0f, gp_color(st->pal.window_bg));
        stroke_round_rect(g, empty_r, 12.0f, gp_color(st->pal.border));
        draw_text(g, L"База людей пока пуста. Нажмите «+ Сфотать с камеры» или «+ Из файла фото».", empty_r, 14.0f, gp_color(st->pal.text_muted), false, Gdiplus::StringAlignmentCenter);
        return;
    }

    const int row_h = 74;
    const int max_scroll = std::max(0, static_cast<int>(st->people.size()) * (row_h + 8) - static_cast<int>(list_h));
    st->scroll_people = std::clamp(st->scroll_people, 0, max_scroll);

    g.SetClip(Gdiplus::RectF{shell.X + 14, list_top, shell.Width - 28, list_h});
    float ry = list_top - static_cast<float>(st->scroll_people);

    for (const auto& p : st->people) {
        if (ry + row_h >= list_top && ry <= list_top + list_h) {
            const bool selected = (st->selected_person_id == p.id);
            const bool hov = is_hovered(st, "select_person", p.id);
            const Gdiplus::RectF row{shell.X + 20, ry, shell.Width - 40, static_cast<float>(row_h)};
            add_hit(st, row, "select_person", p.id);

            fill_round_rect(g, row, 14.0f, gp_color(selected ? st->pal.card_selected : (hov ? st->pal.card_hover : st->pal.window_bg)));
            stroke_round_rect(g, row, 14.0f, gp_color(selected ? st->pal.border_active : st->pal.border), selected ? 1.6f : 1.0f);

            // Реальное фото человека слева (фото -> кто -> где)
            draw_avatar_photo(g, st, p.photo_path, p.name, {row.X + 14, row.Y + 13, 48, 48}, 11.0f);

            // Кто (имя) + Где (группа/отдел) + последний вход / дата добавления
            draw_text(g, utf8_to_wide(p.name), {row.X + 76, row.Y + 12, row.Width - 350, 23}, 15.5f, gp_color(st->pal.text_primary), true);

            const std::wstring t1 = p.photo_count > 0 ? L"FACEID" : L"БЕЗ ФОТО";
            const std::wstring t2 = L"Где: " + utf8_to_wide(p.group);
            const std::wstring t3 = !p.last_seen.empty()
                                        ? ((p.last_action == "Ушёл" ? L"Ушёл в " : L"Зашёл в ") + utf8_to_wide(p.last_seen))
                                        : (L"Добавлен " + utf8_to_wide(format_ru_date(p.added_at)));
            const RgbColor t3_col = !p.last_seen.empty()
                                        ? (p.last_action == "Ушёл" ? st->pal.tag_amber : st->pal.tag_green)
                                        : st->pal.text_muted;
            draw_text(g, t1, {row.X + 76, row.Y + 41, 68, 18}, 11.5f, gp_color(p.photo_count > 0 ? st->pal.tag_green : st->pal.warning), true);
            draw_text(g, L"·  " + t2, {row.X + 146, row.Y + 41, 170, 18}, 11.5f, gp_color(st->pal.tag_blue), false);
            draw_text(g, L"·  " + t3, {row.X + 318, row.Y + 41, 200, 18}, 11.5f, gp_color(t3_col), false);

            // Статус-точка (Внутри / Ушёл / Активен / Выкл) + кнопки действий справа
            RgbColor st_col = st->pal.text_muted;
            std::wstring st_label = L"Выкл";
            if (p.active) {
                if (p.is_inside) {
                    st_col = st->pal.success;
                    st_label = L"Внутри";
                } else if (p.last_action == "Ушёл") {
                    st_col = st->pal.warning;
                    st_label = L"Ушёл";
                } else {
                    st_col = st->pal.tag_blue;
                    st_label = L"Активен";
                }
            }
            Gdiplus::SolidBrush dot(gp_color(st_col));
            g.FillEllipse(&dot, row.X + row.Width - 255, row.Y + 33, 8.0f, 8.0f);
            draw_text(g, st_label, {row.X + row.Width - 242, row.Y + 26, 66, 20}, 12.0f, gp_color(p.is_inside ? st->pal.tag_green : st->pal.text_muted), p.is_inside);

            draw_button(g, st, {row.X + row.Width - 172, row.Y + 21, 76, 32}, p.active ? L"Выкл" : L"Вкл", "toggle_person", p.id);
            draw_button(g, st, {row.X + row.Width - 88, row.Y + 21, 74, 32}, L"Удалить", "delete_person", p.id, false, true);
        }
        ry += row_h + 8;
    }
    g.ResetClip();
}

void render_page_journal(Gdiplus::Graphics& g, AppState* st, float x, float y, float w, float h) {
    draw_text(g, L"ЖУРНАЛ ПОСЕЩЕНИЙ  ·  СОБЫТИЯ FACEID", {x, y, 420, 22}, 11.5f, gp_color(st->pal.text_muted), true);

    const Gdiplus::RectF shell{x, y + 28, w, h - 28};
    fill_round_rect(g, shell, 16.0f, gp_color(st->pal.card_bg));
    stroke_round_rect(g, shell, 16.0f, gp_color(st->pal.border), 1.0f);

    draw_button(g, st, {shell.X + 20, shell.Y + 14, 72, 32}, L"Все", "filter_journal", 0, st->journal_filter == 0);
    draw_button(g, st, {shell.X + 100, shell.Y + 14, 86, 32}, L"Зашли", "filter_journal", 1, st->journal_filter == 1);
    draw_button(g, st, {shell.X + 194, shell.Y + 14, 78, 32}, L"Ушли", "filter_journal", 2, st->journal_filter == 2);
    draw_button(g, st, {shell.X + 280, shell.Y + 14, 118, 32}, L"Неизвестные", "filter_journal", 3, st->journal_filter == 3);

    draw_button(g, st, {shell.X + shell.Width - 186, shell.Y + 14, 166, 32}, L"Экспорт Excel CSV", "export_csv", 0, true);

    std::vector<const JournalItem*> filtered;
    for (const auto& j : st->journal) {
        if (st->journal_filter == 1 && (j.status == "Неизвестный" || j.status == "Ушёл")) continue;
        if (st->journal_filter == 2 && j.status != "Ушёл") continue;
        if (st->journal_filter == 3 && j.status != "Неизвестный") continue;
        filtered.push_back(&j);
    }

    const float list_top = shell.Y + 62;
    const float list_h = shell.Height - 78;

    if (filtered.empty()) {
        const Gdiplus::RectF empty_r{shell.X + 22, list_top + 12, shell.Width - 44, 120};
        fill_round_rect(g, empty_r, 12.0f, gp_color(st->pal.window_bg));
        stroke_round_rect(g, empty_r, 12.0f, gp_color(st->pal.border));
        draw_text(g, L"Записей по выбранному фильтру пока нет.", empty_r, 14.0f, gp_color(st->pal.text_muted), false, Gdiplus::StringAlignmentCenter);
        return;
    }

    const int row_h = 74;
    const int max_scroll = std::max(0, static_cast<int>(filtered.size()) * (row_h + 8) - static_cast<int>(list_h));
    st->scroll_journal = std::clamp(st->scroll_journal, 0, max_scroll);

    g.SetClip(Gdiplus::RectF{shell.X + 14, list_top, shell.Width - 28, list_h});
    float ry = list_top - static_cast<float>(st->scroll_journal);

    for (const auto* item : filtered) {
        if (ry + row_h >= list_top && ry <= list_top + list_h) {
            const bool selected = (st->selected_journal_id == item->id);
            const bool hov = is_hovered(st, "select_journal", item->id);
            const Gdiplus::RectF row{shell.X + 20, ry, shell.Width - 40, static_cast<float>(row_h)};
            add_hit(st, row, "select_journal", item->id);

            fill_round_rect(g, row, 14.0f, gp_color(selected ? st->pal.card_selected : (hov ? st->pal.card_hover : st->pal.window_bg)));
            stroke_round_rect(g, row, 14.0f, gp_color(selected ? st->pal.border_active : st->pal.border), selected ? 1.6f : 1.0f);

            // Реальный снимок лица из камеры (и для известных, и для неизвестных!)
            draw_avatar_photo(g, st, item->photo_path, item->name, {row.X + 14, row.Y + 13, 48, 48}, 11.0f);

            draw_text(g, utf8_to_wide(item->name), {row.X + 76, row.Y + 12, row.Width - 230, 23}, 15.0f, gp_color(st->pal.text_primary), true);

            const bool is_unknown = (item->status == "Неизвестный");
            const bool is_exit = (item->status == "Ушёл");
            const std::wstring entry_tag = is_unknown
                                               ? (L"НЕИЗВЕСТНЫЙ · " + utf8_to_wide(item->time))
                                               : (is_exit
                                                      ? (L"УШЁЛ в " + utf8_to_wide(item->time))
                                                      : (L"ЗАШЁЛ в " + utf8_to_wide(item->time)));
            const RgbColor entry_col = is_unknown ? st->pal.danger : (is_exit ? st->pal.tag_amber : st->pal.tag_green);
            const std::wstring where_tag = L"·  Где: " + utf8_to_wide(item->group + " (" + item->camera_id + ")");
            const std::wstring date_tag = L"·  " + utf8_to_wide(format_ru_date(item->date));

            draw_text(g, entry_tag, {row.X + 76, row.Y + 41, 168, 18}, 11.5f, gp_color(entry_col), true);
            draw_text(g, where_tag, {row.X + 246, row.Y + 41, 240, 18}, 11.5f, gp_color(st->pal.tag_blue), false);
            draw_text(g, date_tag, {row.X + 490, row.Y + 41, 115, 18}, 11.5f, gp_color(st->pal.text_muted), false);

            // Справа индикатор-точка + уверенность и задержка
            const RgbColor dot_col = is_unknown ? st->pal.danger : (is_exit ? st->pal.warning : st->pal.success);
            Gdiplus::SolidBrush dot_br(gp_color(dot_col));
            g.FillEllipse(&dot_br, row.X + row.Width - 134, row.Y + 33, 8.0f, 8.0f);
            const std::wstring metric = !is_unknown
                                            ? (std::to_wstring(item->confidence_pct) + L"%  ·  " + std::to_wstring(item->latency_ms) + L"ms")
                                            : (L"n/a  ·  " + std::to_wstring(item->latency_ms) + L"ms");
            draw_text(g, metric, {row.X + row.Width - 120, row.Y + 26, 108, 22}, 12.0f, gp_color(st->pal.text_muted), false);
        }
        ry += row_h + 8;
    }
    g.ResetClip();
}

void render_page_settings(Gdiplus::Graphics& g, AppState* st, float x, float y, float w, float h) {
    draw_text(g, L"НАСТРОЙКИ ПРИЛОЖЕНИЯ И PYTHON ML", {x, y, 420, 22}, 11.5f, gp_color(st->pal.text_muted), true);

    float cy = y + 28;

    // Карточка 1: Тема оформления
    const Gdiplus::RectF c1{x, cy, w, 74};
    fill_round_rect(g, c1, 14.0f, gp_color(st->pal.card_bg));
    stroke_round_rect(g, c1, 14.0f, gp_color(st->pal.border));
    draw_text(g, L"Оформление (Тёмная / Светлая тема)", {c1.X + 20, c1.Y + 14, 420, 22}, 15.0f, gp_color(st->pal.text_primary), true);
    draw_text(g, st->cfg.theme == ThemeMode::Dark ? L"Сейчас активна: Тёмная графитовая тема" : L"Сейчас активна: Светлая тема", {c1.X + 20, c1.Y + 38, 420, 18}, 12.0f, gp_color(st->pal.text_muted));
    draw_button(g, st, {c1.X + c1.Width - 210, c1.Y + 19, 190, 36}, st->cfg.theme == ThemeMode::Dark ? L"Включить Светлую" : L"Включить Тёмную", "toggle_theme", 0, true);
    cy += 86;

    // Карточка 2: Камера и порог распознавания
    const Gdiplus::RectF c2{x, cy, w, 84};
    fill_round_rect(g, c2, 14.0f, gp_color(st->pal.card_bg));
    stroke_round_rect(g, c2, 14.0f, gp_color(st->pal.border));
    draw_text(g, L"Камера и точность распознавания", {c2.X + 20, c2.Y + 14, 340, 22}, 15.0f, gp_color(st->pal.text_primary), true);
    draw_text(g, L"Индекс веб-камеры (обычно 0) и порог совпадения лица в процентах", {c2.X + 20, c2.Y + 40, 440, 18}, 12.0f, gp_color(st->pal.text_muted));

    draw_text(g, L"Камера #" + std::to_wstring(st->cfg.camera_index), {c2.X + c2.Width - 365, c2.Y + 28, 80, 26}, 13.0f, gp_color(st->pal.tag_blue), true);
    draw_button(g, st, {c2.X + c2.Width - 280, c2.Y + 24, 34, 34}, L"-", "cam_dec", 0);
    draw_button(g, st, {c2.X + c2.Width - 240, c2.Y + 24, 34, 34}, L"+", "cam_inc", 0);

    draw_text(g, L"Порог " + std::to_wstring(st->cfg.threshold_pct) + L"%", {c2.X + c2.Width - 188, c2.Y + 28, 86, 26}, 13.0f, gp_color(st->pal.tag_green), true);
    draw_button(g, st, {c2.X + c2.Width - 96, c2.Y + 24, 34, 34}, L"-", "thr_dec", 0);
    draw_button(g, st, {c2.X + c2.Width - 56, c2.Y + 24, 34, 34}, L"+", "thr_inc", 0);
    cy += 96;

    // Карточка 3: Python ML-движок (диагностика и 1-клик установка)
    const Gdiplus::RectF c3{x, cy, w, 96};
    fill_round_rect(g, c3, 14.0f, gp_color(st->pal.card_bg));
    stroke_round_rect(g, c3, 14.0f, gp_color(st->pal.border));
    draw_text(g, L"Python ML-движок (встроенная связка без сайта)", {c3.X + 20, c3.Y + 14, 420, 22}, 15.0f, gp_color(st->pal.text_primary), true);

    const std::wstring py_info =
        L"Python: " + utf8_to_wide(st->python_exe.empty() ? st->bridge->python_path() : st->python_exe);
    const std::wstring dep_info =
        std::wstring(L"Статус: ") + (st->worker_ready ? L"Подключён" : L"Не запущен") +
        L"   ·   OpenCV: " + (st->cv2_ok ? L"Установлен" : L"Требуется установка") +
        L"   ·   ML: " + utf8_to_wide(st->ml_module);
    draw_text(g, py_info, {c3.X + 20, c3.Y + 38, c3.Width - 390, 18}, 11.5f, gp_color(st->pal.text_muted));
    draw_text(g, dep_info, {c3.X + 20, c3.Y + 60, c3.Width - 390, 18}, 12.0f, gp_color(st->cv2_ok ? st->pal.tag_green : st->pal.warning), true);

    draw_button(g, st, {c3.X + c3.Width - 366, c3.Y + 30, 164, 36}, L"Перезапустить ML", "restart_worker", 0);
    draw_button(g, st, {c3.X + c3.Width - 192, c3.Y + 30, 172, 36}, st->installing_deps ? L"Установка..." : L"Установить OpenCV", "install_deps", 0, true);
    cy += 108;

    // Карточка 4: Живой лог
    const float log_h = std::max(120.0f, y + h - cy);
    const Gdiplus::RectF c4{x, cy, w, log_h};
    fill_round_rect(g, c4, 14.0f, gp_color(st->pal.log_bg));
    stroke_round_rect(g, c4, 14.0f, gp_color(st->pal.border));
    draw_text(g, L"СИСТЕМНЫЙ ЖУРНАЛ ДВИЖКА", {c4.X + 16, c4.Y + 10, 300, 18}, 10.5f, gp_color(st->pal.text_muted), true);

    const int max_lines = std::max(3, static_cast<int>((log_h - 38) / 18));
    const size_t start_idx = st->logs.size() > static_cast<size_t>(max_lines) ? st->logs.size() - static_cast<size_t>(max_lines) : 0;
    float ly = c4.Y + 32;
    for (size_t i = start_idx; i < st->logs.size(); ++i) {
        draw_text(g, utf8_to_wide(st->logs[i]), {c4.X + 16, ly, c4.Width - 32, 18}, 12.0f, gp_color(st->pal.log_text), false, Gdiplus::StringAlignmentNear, Gdiplus::StringAlignmentCenter, L"Consolas");
        ly += 18;
    }
}

void render_frame(AppState* st, HDC screen_dc, int phys_width, int phys_height) {
    HDC mem_dc = CreateCompatibleDC(screen_dc);
    HBITMAP mem_bmp = CreateCompatibleBitmap(screen_dc, phys_width, phys_height);
    HGDIOBJ old_bmp = SelectObject(mem_dc, mem_bmp);

    const float s = (st->dpi_scale >= 0.75f && st->dpi_scale <= 5.0f) ? st->dpi_scale : 1.0f;
    const float width = static_cast<float>(phys_width) / s;
    const float height = static_cast<float>(phys_height) / s;

    Gdiplus::Graphics g(mem_dc);
    g.SetSmoothingMode(Gdiplus::SmoothingModeHighQuality);
    g.SetPixelOffsetMode(Gdiplus::PixelOffsetModeHighQuality);
    g.SetInterpolationMode(Gdiplus::InterpolationModeHighQualityBicubic);
    g.SetCompositingQuality(Gdiplus::CompositingQualityHighQuality);
    g.SetTextRenderingHint(Gdiplus::TextRenderingHintClearTypeGridFit);
    g.ScaleTransform(s, s);

    st->hits.clear();

    // 1. Базовый фон окна (рисуется прямо в нативных физических пикселях 2K/4K без мыльного растяжения!)
    Gdiplus::SolidBrush bg_br(gp_color(st->pal.window_bg));
    g.FillRectangle(&bg_br, 0.0f, 0.0f, width, height);

    // 2. Кастомная верхняя панель (Titlebar, 44 DIP — как «INCY v3.9.1» на референсе!)
    const float tb_h = 44.0f;
    Gdiplus::SolidBrush tb_br(gp_color(st->pal.titlebar_bg));
    g.FillRectangle(&tb_br, 0.0f, 0.0f, width, tb_h);
    Gdiplus::Pen sep_pen(gp_color(st->pal.border), 1.0f);
    g.DrawLine(&sep_pen, 0.0f, tb_h, width, tb_h);

    draw_text(g, L"FACE", {16, 0, 56, tb_h}, 15.0f, gp_color(st->pal.tag_blue), true);
    draw_text(g, L"v4.4", {64, 1, 44, tb_h}, 12.5f, gp_color(st->pal.text_muted), false);
    const wchar_t* page_title = L"·  Главная";
    if (st->page == PageId::People) page_title = L"·  База людей";
    else if (st->page == PageId::Journal) page_title = L"·  Журнал";
    else if (st->page == PageId::Settings) page_title = L"·  Настройки";
    draw_text(g, page_title, {108, 1, 220, tb_h}, 12.5f, gp_color(st->pal.text_muted), false);

    // Кнопки окна справа (—  □  ×)
    const float wb_w = 46.0f;
    const Gdiplus::RectF r_min{width - wb_w * 3, 0, wb_w, tb_h};
    const Gdiplus::RectF r_max{width - wb_w * 2, 0, wb_w, tb_h};
    const Gdiplus::RectF r_cls{width - wb_w * 1, 0, wb_w, tb_h};
    add_hit(st, r_min, "win_min");
    add_hit(st, r_max, "win_max");
    add_hit(st, r_cls, "win_close");

    if (is_hovered(st, "win_min")) {
        Gdiplus::SolidBrush hbr(gp_color(st->pal.card_hover));
        g.FillRectangle(&hbr, r_min);
    }
    if (is_hovered(st, "win_max")) {
        Gdiplus::SolidBrush hbr(gp_color(st->pal.card_hover));
        g.FillRectangle(&hbr, r_max);
    }
    if (is_hovered(st, "win_close")) {
        Gdiplus::SolidBrush hbr(gp_color(st->pal.danger));
        g.FillRectangle(&hbr, r_cls);
    }

    Gdiplus::Pen wc_pen(gp_color(st->pal.text_primary), 1.4f);
    g.DrawLine(&wc_pen, r_min.X + 17, r_min.Y + 22, r_min.X + 29, r_min.Y + 22);
    g.DrawRectangle(&wc_pen, r_max.X + 18, r_max.Y + 17, 10.0f, 10.0f);
    Gdiplus::Pen cls_pen(is_hovered(st, "win_close") ? Gdiplus::Color(255, 255, 255, 255) : gp_color(st->pal.text_primary), 1.5f);
    g.DrawLine(&cls_pen, r_cls.X + 18, r_cls.Y + 17, r_cls.X + 28, r_cls.Y + 27);
    g.DrawLine(&cls_pen, r_cls.X + 28, r_cls.Y + 17, r_cls.X + 18, r_cls.Y + 27);

    // 3. Левая узкая панель навигации (68 DIP — точная композиция референса!)
    const float sb_w = 68.0f;
    Gdiplus::SolidBrush sb_br(gp_color(st->pal.sidebar_bg));
    g.FillRectangle(&sb_br, 0.0f, tb_h, sb_w, height - tb_h);
    g.DrawLine(&sep_pen, sb_w, tb_h, sb_w, height);

    // Лавандовый скруглённый бейдж FA (как «IN» на референсе!)
    const Gdiplus::RectF brand_r{13.0f, tb_h + 18.0f, 42.0f, 42.0f};
    fill_round_rect(g, brand_r, 12.0f, gp_color(st->pal.brand_badge));
    draw_text(g, L"FA", brand_r, 17.0f, gp_color(st->pal.brand_text), true, Gdiplus::StringAlignmentCenter);

    // 4 кнопки-страницы в сайдбаре
    const float nav_start_y = tb_h + 84.0f;
    for (int i = 0; i < 4; ++i) {
        const Gdiplus::RectF nr{11.0f, nav_start_y + i * 56.0f, 46.0f, 46.0f};
        add_hit(st, nr, "nav_page", i);
        const bool active = (static_cast<int>(st->page) == i);
        const bool hov = is_hovered(st, "nav_page", i);
        if (active) {
            fill_round_rect(g, nr, 12.0f, gp_color(st->pal.card_hover));
            stroke_round_rect(g, nr, 12.0f, gp_color(st->pal.border_active, 110), 1.0f);
        } else if (hov) {
            fill_round_rect(g, nr, 12.0f, gp_color(st->pal.card_hover, 150));
        }

        const Gdiplus::Color icon_col = active ? gp_color(st->pal.tag_blue) : gp_color(st->pal.text_muted);
        const float cx = nr.X + nr.Width * 0.5f;
        const float cy = nr.Y + nr.Height * 0.5f;
        if (i == 0) draw_icon_shield(g, cx, cy, icon_col);
        else if (i == 1) draw_icon_users(g, cx, cy, icon_col);
        else if (i == 2) draw_icon_journal(g, cx, cy, icon_col);
        else draw_icon_gear(g, cx, cy, icon_col);
    }

    // Кнопка быстрого переключения темы внизу левого сайдбара
    const Gdiplus::RectF theme_r{11.0f, height - 62.0f, 46.0f, 46.0f};
    add_hit(st, theme_r, "toggle_theme");
    const bool theme_hov = is_hovered(st, "toggle_theme");
    if (theme_hov) {
        fill_round_rect(g, theme_r, 12.0f, gp_color(st->pal.card_hover));
    }
    draw_icon_theme(
        g,
        theme_r.X + 23.0f,
        theme_r.Y + 23.0f,
        st->cfg.theme == ThemeMode::Dark,
        gp_color(st->pal.tag_amber),
        gp_color(theme_hov ? st->pal.card_hover : st->pal.sidebar_bg));

    // 4. Основная область активной страницы
    const float cx = sb_w + 22.0f;
    const float cy = tb_h + 18.0f;
    const float cw = width - sb_w - 44.0f;
    const float ch = height - tb_h - 36.0f;

    switch (st->page) {
        case PageId::Home:
            render_page_home(g, st, cx, cy, cw, ch);
            break;
        case PageId::People:
            render_page_people(g, st, cx, cy, cw, ch);
            break;
        case PageId::Journal:
            render_page_journal(g, st, cx, cy, cw, ch);
            break;
        case PageId::Settings:
            render_page_settings(g, st, cx, cy, cw, ch);
            break;
    }

    // 5. Плавный Toast поверх интерфейса
    if (st->toast_visible && !st->toast_text.empty()) {
        const float tw = std::min(460.0f, cw);
        const Gdiplus::RectF tr{width - tw - 24.0f, height - 60.0f, tw, 40.0f};
        RgbColor accent_col = st->pal.accent;
        if (st->toast_kind == "success") accent_col = st->pal.success;
        else if (st->toast_kind == "error") accent_col = st->pal.danger;
        else if (st->toast_kind == "warning") accent_col = st->pal.warning;

        fill_round_rect(g, tr, 10.0f, gp_color(st->pal.card_selected, 245));
        stroke_round_rect(g, tr, 10.0f, gp_color(accent_col), 1.4f);
        draw_text(g, utf8_to_wide(st->toast_text), {tr.X + 14, tr.Y, tr.Width - 28, tr.Height}, 13.0f, gp_color(st->pal.text_primary), false);
    }

    // Внешняя тонкая рамка окна
    Gdiplus::Pen win_brd(gp_color(st->pal.border), 1.0f / s);
    g.DrawRectangle(&win_brd, 0.5f / s, 0.5f / s, width - 1.0f / s, height - 1.0f / s);

    BitBlt(screen_dc, 0, 0, phys_width, phys_height, mem_dc, 0, 0, SRCCOPY);
    SelectObject(mem_dc, old_bmp);
    DeleteObject(mem_bmp);
    DeleteDC(mem_dc);
}

// --- Обработка событий от Python ML-воркера ---

void handle_worker_json(AppState* st, const std::string& json_line) {
    const std::string ev = json_get_string(json_line, "event");
    if (ev.empty()) {
        push_log(st, json_line);
        return;
    }

    if (ev == "log") {
        push_log(st, json_get_string(json_line, "message"));
    } else if (ev == "status") {
        st->worker_ready = true;
        st->python_exe = json_get_string(json_line, "python_exe", st->python_exe);
        st->python_version = json_get_string(json_line, "python_version");
        st->cv2_ok = json_get_bool(json_line, "cv2_ok", false);
        st->ml_ok = json_get_bool(json_line, "ml_ok", false);
        st->ml_module = json_get_string(json_line, "ml_module", "none");
        st->camera_running = json_get_bool(json_line, "camera_running", false);
        st->people_count = json_get_int(json_line, "people_count", st->people_count);
        st->inside_count = json_get_int(json_line, "inside_count", st->inside_count);
        st->today_visits = json_get_int(json_line, "today_visits", st->today_visits);
    } else if (ev == "people_list") {
        st->people.clear();
        int inside = 0;
        for (const auto& obj : json_get_object_array(json_line, "items")) {
            PersonItem p;
            p.id = json_get_int(obj, "id");
            p.name = json_get_string(obj, "name");
            p.group = json_get_string(obj, "group", "Общая");
            p.active = json_get_bool(obj, "active", true);
            p.photo_count = json_get_int(obj, "photo_count", 0);
            p.photo_path = json_get_string(obj, "photo_path");
            p.added_at = json_get_string(obj, "added_at");
            p.last_seen = json_get_string(obj, "last_seen");
            p.is_inside = json_get_bool(obj, "is_inside", false);
            p.last_action = json_get_string(obj, "last_action");
            if (p.is_inside) ++inside;
            st->people.push_back(std::move(p));
        }
        st->people_count = static_cast<int>(st->people.size());
        st->inside_count = inside;
    } else if (ev == "journal_list") {
        st->journal.clear();
        for (const auto& obj : json_get_object_array(json_line, "items")) {
            JournalItem j;
            j.id = json_get_int(obj, "id");
            j.name = json_get_string(obj, "name");
            j.group = json_get_string(obj, "group");
            j.date = json_get_string(obj, "date");
            j.time = json_get_string(obj, "time");
            j.status = json_get_string(obj, "status");
            j.confidence_pct = json_get_int(obj, "confidence_pct");
            j.latency_ms = json_get_int(obj, "latency_ms");
            j.camera_id = json_get_string(obj, "camera_id", "Камера #0");
            j.photo_path = json_get_string(obj, "photo_path");
            st->journal.push_back(std::move(j));
        }
    } else if (ev == "journal_added") {
        st->today_visits = json_get_int(json_line, "today_visits", st->today_visits + 1);
        st->inside_count = json_get_int(json_line, "inside_count", st->inside_count);
        st->bridge->send_command("{\"cmd\":\"list_journal\"}");
    } else if (ev == "camera_started") {
        st->camera_running = true;
        show_toast(st, "Веб-камера FaceID запущена", "success");
    } else if (ev == "camera_stopped") {
        st->camera_running = false;
        st->live_bmp.clear();
    } else if (ev == "camera_error") {
        st->camera_running = false;
        show_toast(st, json_get_string(json_line, "message", "Ошибка камеры"), "error");
    } else if (ev == "frame") {
        st->live_faces = json_get_int(json_line, "faces");
        st->live_latency_ms = json_get_int(json_line, "latency_ms");
        st->live_confidence = json_get_int(json_line, "confidence_pct");
        st->live_matched_name = json_get_string(json_line, "matched_name");
        const std::string path = json_get_string(json_line, "path");
        if (!path.empty()) {
            std::ifstream in(std::filesystem::path(utf8_to_wide(path)), std::ios::binary);
            if (in.is_open()) {
                st->live_bmp.assign(std::istreambuf_iterator<char>(in), std::istreambuf_iterator<char>());
            }
        }
    } else if (ev == "toast") {
        show_toast(st, json_get_string(json_line, "message"), json_get_string(json_line, "kind", "info"));
    } else if (ev == "install_started") {
        st->installing_deps = true;
        show_toast(st, "Установка OpenCV/NumPy/Pillow началась...", "info");
    } else if (ev == "install_done") {
        st->installing_deps = false;
        const bool ok = json_get_bool(json_line, "ok", false);
        show_toast(st, ok ? "Зависимости установлены! Нажмите «Перезапустить ML»." : "Ошибка pip — смотрите журнал.", ok ? "success" : "error");
    }
}

void start_python_worker(AppState* st) {
    st->worker_ready = false;
    st->camera_running = false;
    push_log(st, "[C++] Запуск встроенного Python ML-воркера...");
    const bool ok = st->bridge->start_worker([st](const std::string& line) {
        if (!st->hwnd) return;
        auto* copy = new std::string(line);
        if (!PostMessageW(st->hwnd, WM_APP_WORKER_EVENT, 0, reinterpret_cast<LPARAM>(copy))) {
            delete copy;
        }
    });
    if (!ok) {
        show_toast(st, st->bridge->last_error(), "error");
    }
}

void handle_click_action(AppState* st, const std::string& action, int payload) {
    if (action == "win_min") {
        ShowWindow(st->hwnd, SW_MINIMIZE);
    } else if (action == "win_max") {
        ShowWindow(st->hwnd, IsZoomed(st->hwnd) ? SW_RESTORE : SW_MAXIMIZE);
    } else if (action == "win_close") {
        DestroyWindow(st->hwnd);
    } else if (action == "nav_page") {
        st->page = static_cast<PageId>(std::clamp(payload, 0, 3));
        if (st->page == PageId::People) st->bridge->send_command("{\"cmd\":\"list_people\"}");
        if (st->page == PageId::Journal) st->bridge->send_command("{\"cmd\":\"list_journal\"}");
    } else if (action == "toggle_theme") {
        st->cfg.theme = toggle_theme_mode(st->cfg.theme);
        st->pal = get_theme_palette(st->cfg.theme);
        save_app_config(st->ini_path, st->cfg);
        apply_window_dwm_style(st->hwnd, st->pal.use_dark_titlebar);
        show_toast(st, st->cfg.theme == ThemeMode::Dark ? "Включена тёмная тема" : "Включена светлая тема", "info");
    } else if (action == "refresh_all") {
        st->bridge->send_command("{\"cmd\":\"status\"}");
        st->bridge->send_command("{\"cmd\":\"list_people\"}");
        st->bridge->send_command("{\"cmd\":\"list_journal\"}");
        show_toast(st, "Данные обновлены", "info");
    } else if (action == "start_camera") {
        if (!st->worker_ready) {
            show_toast(st, "Python ML не запущен — проверьте раздел Настройки.", "error");
        } else {
            st->bridge->send_command("{\"cmd\":\"start_camera\",\"camera_index\":" + std::to_string(st->cfg.camera_index) +
                                     ",\"threshold_pct\":" + std::to_string(st->cfg.threshold_pct) + "}");
        }
    } else if (action == "stop_camera") {
        st->bridge->send_command("{\"cmd\":\"stop_camera\"}");
    } else if (action == "snap_recognize") {
        st->bridge->send_command("{\"cmd\":\"snap_recognize\"}");
    } else if (action == "add_person_camera") {
        std::string name, group;
        if (prompt_person_details(st->hwnd, st->dpi_scale, L"Добавить человека (снимок с камеры)", name, group)) {
            st->bridge->send_command("{\"cmd\":\"add_person\",\"name\":\"" + json_escape(name) + "\",\"group\":\"" +
                                     json_escape(group) + "\",\"from_camera\":true,\"camera_index\":" +
                                     std::to_string(st->cfg.camera_index) + "}");
        }
    } else if (action == "add_person_file") {
        const std::string photo = pick_image_file(st->hwnd);
        if (!photo.empty()) {
            std::string name, group;
            if (prompt_person_details(st->hwnd, st->dpi_scale, L"Добавить человека по фото", name, group)) {
                st->bridge->send_command("{\"cmd\":\"add_person\",\"name\":\"" + json_escape(name) + "\",\"group\":\"" +
                                         json_escape(group) + "\",\"from_camera\":false,\"photo_path\":\"" +
                                         json_escape(photo) + "\"}");
            }
        }
    } else if (action == "select_person") {
        st->selected_person_id = payload;
    } else if (action == "toggle_person") {
        st->bridge->send_command("{\"cmd\":\"toggle_person\",\"id\":" + std::to_string(payload) + "}");
    } else if (action == "delete_person") {
        st->bridge->send_command("{\"cmd\":\"delete_person\",\"id\":" + std::to_string(payload) + "}");
    } else if (action == "select_journal") {
        st->selected_journal_id = payload;
    } else if (action == "filter_journal") {
        st->journal_filter = payload;
        st->scroll_journal = 0;
    } else if (action == "export_csv") {
        st->bridge->send_command("{\"cmd\":\"export_csv\"}");
    } else if (action == "cam_dec") {
        st->cfg.camera_index = std::max(0, st->cfg.camera_index - 1);
        save_app_config(st->ini_path, st->cfg);
    } else if (action == "cam_inc") {
        st->cfg.camera_index = std::min(5, st->cfg.camera_index + 1);
        save_app_config(st->ini_path, st->cfg);
    } else if (action == "thr_dec") {
        st->cfg.threshold_pct = std::max(45, st->cfg.threshold_pct - 2);
        save_app_config(st->ini_path, st->cfg);
        st->bridge->send_command("{\"cmd\":\"set_threshold\",\"threshold_pct\":" + std::to_string(st->cfg.threshold_pct) + "}");
    } else if (action == "thr_inc") {
        st->cfg.threshold_pct = std::min(96, st->cfg.threshold_pct + 2);
        save_app_config(st->ini_path, st->cfg);
        st->bridge->send_command("{\"cmd\":\"set_threshold\",\"threshold_pct\":" + std::to_string(st->cfg.threshold_pct) + "}");
    } else if (action == "restart_worker") {
        start_python_worker(st);
    } else if (action == "install_deps") {
        if (!st->installing_deps) {
            st->bridge->send_command("{\"cmd\":\"install_deps\"}");
        }
    }
    InvalidateRect(st->hwnd, nullptr, FALSE);
}

LRESULT CALLBACK main_wnd_proc(HWND hwnd, UINT msg, WPARAM wParam, LPARAM lParam) {
    auto* st = reinterpret_cast<AppState*>(GetWindowLongPtrW(hwnd, GWLP_USERDATA));

    switch (msg) {
        case WM_CREATE: {
            auto* cs = reinterpret_cast<CREATESTRUCTW*>(lParam);
            st = static_cast<AppState*>(cs->lpCreateParams);
            st->hwnd = hwnd;
            st->dpi = query_window_dpi(hwnd);
            st->dpi_scale = compute_dpi_scale(st->dpi);
            SetWindowLongPtrW(hwnd, GWLP_USERDATA, reinterpret_cast<LONG_PTR>(st));
            st->pal = get_theme_palette(st->cfg.theme);
            apply_window_dwm_style(hwnd, st->pal.use_dark_titlebar);
            start_python_worker(st);
            return 0;
        }

        case WM_DPICHANGED: {
            if (st) {
                const UINT new_dpi = HIWORD(wParam);
                st->dpi = (new_dpi >= 72 && new_dpi <= 480) ? new_dpi : query_window_dpi(hwnd);
                st->dpi_scale = compute_dpi_scale(st->dpi);
                if (const auto* suggested = reinterpret_cast<const RECT*>(lParam)) {
                    SetWindowPos(
                        hwnd,
                        nullptr,
                        suggested->left,
                        suggested->top,
                        suggested->right - suggested->left,
                        suggested->bottom - suggested->top,
                        SWP_NOZORDER | SWP_NOACTIVATE);
                }
                InvalidateRect(hwnd, nullptr, FALSE);
            }
            return 0;
        }

        case WM_NCCALCSIZE: {
            if (wParam == TRUE) return 0;  // Убираем стандартную рамку — рисуем свой гладкий titlebar
            break;
        }

        case WM_GETMINMAXINFO: {
            auto* mmi = reinterpret_cast<MINMAXINFO*>(lParam);
            const float s = st ? st->dpi_scale : 1.0f;
            mmi->ptMinTrackSize.x = scale_dip_px(940.0f, s);
            mmi->ptMinTrackSize.y = scale_dip_px(620.0f, s);
            return 0;
        }

        case WM_NCHITTEST: {
            POINT pt{GET_X_LPARAM(lParam), GET_Y_LPARAM(lParam)};
            ScreenToClient(hwnd, &pt);
            RECT rc{};
            GetClientRect(hwnd, &rc);
            const float s = st ? st->dpi_scale : 1.0f;
            const int b = std::max(6, scale_dip_px(6.0f, s));
            const bool left = pt.x < b;
            const bool right = pt.x >= rc.right - b;
            const bool top = pt.y < b;
            const bool bottom = pt.y >= rc.bottom - b;
            if (top && left) return HTTOPLEFT;
            if (top && right) return HTTOPRIGHT;
            if (bottom && left) return HTBOTTOMLEFT;
            if (bottom && right) return HTBOTTOMRIGHT;
            if (left) return HTLEFT;
            if (right) return HTRIGHT;
            if (top) return HTTOP;
            if (bottom) return HTBOTTOM;
            if (pt.y < scale_dip_px(44.0f, s) && pt.x < rc.right - scale_dip_px(138.0f, s)) return HTCAPTION;
            return HTCLIENT;
        }

        case WM_ERASEBKGND:
            return 1;  // Двойная буферизация в WM_PAINT — полностью убирает мерцание!

        case WM_PAINT: {
            PAINTSTRUCT ps{};
            HDC hdc = BeginPaint(hwnd, &ps);
            RECT rc{};
            GetClientRect(hwnd, &rc);
            if (rc.right > 0 && rc.bottom > 0 && st) {
                render_frame(st, hdc, rc.right, rc.bottom);
            }
            EndPaint(hwnd, &ps);
            return 0;
        }

        case WM_MOUSEMOVE: {
            if (!st) break;
            if (!st->tracking_mouse) {
                TRACKMOUSEEVENT tme{sizeof(TRACKMOUSEEVENT), TME_LEAVE, hwnd, 0};
                TrackMouseEvent(&tme);
                st->tracking_mouse = true;
            }
            const float mx = unscale_px_dip(GET_X_LPARAM(lParam), st->dpi_scale);
            const float my = unscale_px_dip(GET_Y_LPARAM(lParam), st->dpi_scale);
            std::string found_act;
            int found_pay = 0;
            // Идём с конца (кнопки внутри строк лежат поверх самой строки)
            for (auto it = st->hits.rbegin(); it != st->hits.rend(); ++it) {
                if (it->rect.Contains(mx, my)) {
                    found_act = it->action;
                    found_pay = it->payload;
                    break;
                }
            }
            if (found_act != st->hovered_action || found_pay != st->hovered_payload) {
                st->hovered_action = found_act;
                st->hovered_payload = found_pay;
                SetCursor(LoadCursorW(nullptr, found_act.empty() ? IDC_ARROW : IDC_HAND));
                InvalidateRect(hwnd, nullptr, FALSE);
            }
            return 0;
        }

        case WM_SETCURSOR: {
            if (st && LOWORD(lParam) == HTCLIENT) {
                SetCursor(LoadCursorW(nullptr, st->hovered_action.empty() ? IDC_ARROW : IDC_HAND));
                return TRUE;
            }
            break;
        }

        case WM_MOUSELEAVE: {
            if (st) {
                st->tracking_mouse = false;
                st->hovered_action.clear();
                st->hovered_payload = 0;
                InvalidateRect(hwnd, nullptr, FALSE);
            }
            return 0;
        }

        case WM_LBUTTONUP: {
            if (!st) break;
            const float mx = unscale_px_dip(GET_X_LPARAM(lParam), st->dpi_scale);
            const float my = unscale_px_dip(GET_Y_LPARAM(lParam), st->dpi_scale);
            for (auto it = st->hits.rbegin(); it != st->hits.rend(); ++it) {
                if (it->rect.Contains(mx, my)) {
                    handle_click_action(st, it->action, it->payload);
                    break;
                }
            }
            return 0;
        }

        case WM_MOUSEWHEEL: {
            if (!st) break;
            const int delta = GET_WHEEL_DELTA_WPARAM(wParam);
            const int step = (delta > 0) ? -48 : 48;
            if (st->page == PageId::People) st->scroll_people = std::max(0, st->scroll_people + step);
            if (st->page == PageId::Journal) st->scroll_journal = std::max(0, st->scroll_journal + step);
            InvalidateRect(hwnd, nullptr, FALSE);
            return 0;
        }

        case WM_TIMER: {
            if (wParam == TIMER_TOAST_ID && st) {
                st->toast_visible = false;
                KillTimer(hwnd, TIMER_TOAST_ID);
                InvalidateRect(hwnd, nullptr, FALSE);
            }
            return 0;
        }

        case WM_APP_WORKER_EVENT: {
            std::unique_ptr<std::string> line(reinterpret_cast<std::string*>(lParam));
            if (st && line) {
                handle_worker_json(st, *line);
                InvalidateRect(hwnd, nullptr, FALSE);
            }
            return 0;
        }

        case WM_SIZE:
            InvalidateRect(hwnd, nullptr, FALSE);
            return 0;

        case WM_DESTROY: {
            if (st) {
                if (st->bridge) {
                    st->bridge->stop_worker();
                }
                st->thumb_cache.clear();
            }
            PostQuitMessage(0);
            return 0;
        }
    }
    return DefWindowProcW(hwnd, msg, wParam, lParam);
}

}  // namespace

int WINAPI wWinMain(HINSTANCE hInstance, HINSTANCE, PWSTR, int nCmdShow) {
    // Включаем нативную поддержку высокого DPI (2K 150%, 4K 200%) ДО создания окон и GDI+!
    enable_high_dpi_awareness();

    Gdiplus::GdiplusStartupInput gp_in;
    ULONG_PTR gp_token = 0;
    Gdiplus::GdiplusStartup(&gp_token, &gp_in, nullptr);

    wchar_t exe_buf[MAX_PATH]{};
    GetModuleFileNameW(nullptr, exe_buf, MAX_PATH);
    const std::filesystem::path exe_dir = std::filesystem::path(exe_buf).parent_path();

    AppState state;
    state.dpi = query_window_dpi(nullptr);
    state.dpi_scale = compute_dpi_scale(state.dpi);
    state.project_root = faceaccess::find_project_root(exe_dir);
    state.ini_path = state.project_root / "faceaccess_app.ini";
    state.cfg = faceaccess::load_app_config(state.ini_path);
    state.bridge = std::make_unique<faceaccess::PythonBridge>(state.project_root);

    WNDCLASSEXW wc{};
    wc.cbSize = sizeof(wc);
    wc.style = CS_HREDRAW | CS_VREDRAW | CS_DBLCLKS;
    wc.lpfnWndProc = main_wnd_proc;
    wc.hInstance = hInstance;
    wc.hIcon = LoadIconW(hInstance, MAKEINTRESOURCEW(101));
    wc.hIconSm = LoadIconW(hInstance, MAKEINTRESOURCEW(101));
    wc.hCursor = LoadCursorW(nullptr, IDC_ARROW);
    wc.lpszClassName = L"FaceAccessModernDesktopWindow";
    RegisterClassExW(&wc);

    RECT wa{0, 0, GetSystemMetrics(SM_CXSCREEN), GetSystemMetrics(SM_CYSCREEN)};
    SystemParametersInfoW(SPI_GETWORKAREA, 0, &wa, 0);
    const int wa_w = std::max(800, static_cast<int>(wa.right - wa.left));
    const int wa_h = std::max(600, static_cast<int>(wa.bottom - wa.top));

    const int win_w = std::min(scale_dip_px(1120.0f, state.dpi_scale), wa_w - 40);
    const int win_h = std::min(scale_dip_px(700.0f, state.dpi_scale), wa_h - 40);
    const int sx = wa.left + (wa_w - win_w) / 2;
    const int sy = wa.top + (wa_h - win_h) / 2;

    HWND hwnd = CreateWindowExW(
        0,
        wc.lpszClassName,
        L"FaceAccess Desktop v4.4",
        WS_POPUP | WS_THICKFRAME | WS_MINIMIZEBOX | WS_MAXIMIZEBOX | WS_SYSMENU,
        sx,
        sy,
        win_w,
        win_h,
        nullptr,
        nullptr,
        hInstance,
        &state);

    if (!hwnd) {
        Gdiplus::GdiplusShutdown(gp_token);
        return 1;
    }

    ShowWindow(hwnd, nCmdShow);
    UpdateWindow(hwnd);

    MSG msg{};
    while (GetMessageW(&msg, nullptr, 0, 0) > 0) {
        TranslateMessage(&msg);
        DispatchMessageW(&msg);
    }

    state.thumb_cache.clear();
    Gdiplus::GdiplusShutdown(gp_token);
    return 0;
}

#else

// Кросс-платформенная сборка для Linux / macOS (консольный клиент к ml_worker.py)
int main(int argc, char** argv) {
    using namespace faceaccess;

    const auto root = find_project_root(std::filesystem::current_path());
    const auto ini_path = root / "faceaccess_app.ini";
    AppConfig cfg = load_app_config(ini_path);

    for (int i = 1; i < argc; ++i) {
        std::string arg = argv[i];
        if (arg == "--theme" && i + 1 < argc) {
            cfg.theme = parse_theme(argv[++i]);
            save_app_config(ini_path, cfg);
        }
    }

    PythonBridge bridge(root);
    std::cout << "[FaceAccess C++17 v4.4] Корень: " << root << " | Тема: " << theme_to_string(cfg.theme) << "\n";
    if (!bridge.start_worker([](const std::string& line) {
            const std::string ev = json_get_string(line, "event");
            if (ev == "log" || ev == "toast") {
                std::cout << "  " << json_get_string(line, "message") << "\n";
            } else if (ev == "status") {
                std::cout << "  [status] Python " << json_get_string(line, "python_version")
                          << " | OpenCV=" << (json_get_bool(line, "cv2_ok") ? "OK" : "NO")
                          << " | People=" << json_get_int(line, "people_count")
                          << " | Inside=" << json_get_int(line, "inside_count") << "\n";
            }
        })) {
        std::cerr << "[Ошибка] " << bridge.last_error() << "\n";
        return 1;
    }

    std::this_thread::sleep_for(std::chrono::milliseconds(400));
    bridge.stop_worker();
    return 0;
}

#endif
