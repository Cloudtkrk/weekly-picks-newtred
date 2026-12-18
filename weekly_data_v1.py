#!/usr/bin/env python3
"""
TikTok Shop 週次おすすめ商品データ v1 (スコアリングなし版)
条件フィルタ + タグ付け + 売上順で整理して Excel / Discordテキストを出力
"""
import argparse
import datetime as dt
import sys

import os

import pandas as pd
import requests

sys.path.insert(0, ".")
from weekly_picks import (load_videos, load_products, tag_and_filter,
                          fmt_money, pct_rank, load_own_list, load_tap_list,
                          find_col_prefix, find_col, read_table, INPUT_EXTS, CONFIG)


def index_own_rows(rows: list[dict]) -> tuple[dict, dict]:
    """案件リストの行を (商品ID→行, 正規化商品名→行) の2つの辞書に索引する。
    名前側は先に出てきた行を優先 (リスト内の重複商品名で上書きしない)"""
    from weekly_picks import norm_name
    by_id, by_name = {}, {}
    for r in rows:
        pid = str(r.get("商品ID", "")).strip()
        if pid:
            by_id.setdefault(pid, r)
        by_name.setdefault(norm_name(str(r.get("商品名", ""))), r)
    return by_id, by_name


def apply_own_list(tbl: pd.DataFrame, sources: list[tuple[str, dict, dict]]
                   ) -> tuple[pd.DataFrame, dict]:
    """案件リストと突合し、一致した商品は遷移先をアフィリエイトリンクに
    差し替え + 🎁自社サンプル可バッジを付与。商品IDで一致が最優先、
    同名・別IDの再出品にも当たるよう正規化商品名でもフォールバック突合する。

    sources は (リスト名, 商品ID索引, 商品名索引) を優先度順に並べたリスト。
    先に一致したリストのリンクを採用するので、TAP案件のように「そのリンクを
    使ってほしい」ものを先頭に置く。戻り値の内訳はリスト名ごとの一致件数"""
    import re
    from weekly_picks import norm_name
    overrides = CONFIG.get("own_overrides", {})
    sources = [s for s in sources if s[1] or s[2]]
    if not sources and not overrides:
        return tbl, {}
    links, badges = [], []
    n = {name: 0 for name, _, _ in sources}
    n["手動指定"] = 0
    for link, badge, name in zip(tbl["商品リンク"], tbl["バッジ"], tbl["商品名"]):
        m = re.search(r"/product/(\d+)", str(link))
        pid, key = (m.group(1) if m else None), norm_name(str(name))
        row = None
        if pid in overrides:            # CONFIGの手動指定はリストより優先
            url = overrides[pid]
            if url:
                n["手動指定"] += 1
                row = {"アフィリエイトリンク": url}
        else:
            for src_name, by_id, by_name in sources:
                row = (by_id.get(pid) if pid else None) or by_name.get(key)
                if row:
                    n[src_name] += 1
                    break
        if row:
            links.append(row["アフィリエイトリンク"])
            if "🎁" not in badge:
                badge = (badge + "・" if badge else "") + "🎁自社サンプル可"
        else:
            links.append(link)
            if pid in overrides and "🎁" in badge:
                # 取り下げ指定。own_sample_brands 等で付いた🎁も外す
                badge = "・".join(p for p in badge.split("・") if "🎁" not in p)
        badges.append(badge)
    tbl = tbl.copy()
    tbl["商品リンク"] = links
    tbl["バッジ"] = badges
    return tbl, n


def build_table(prod: pd.DataFrame, videos: pd.DataFrame,
                small_keys: set | None = None, hot_badges: bool = False) -> pd.DataFrame:
    """商品×直近7日動画実績を突合して表示用テーブルを作る。
    small_keys: フォロワー少クリエイター動画エクスポートに売上が載っていた商品キー
    (=実績の少ないクリエイターでも売れている実証。🔰判定に使う)"""
    vc = ["recent_video_gmv_7d", "n_videos_7d", "n_new_posts",
          "median_gpm", "organic_gmv_share"]
    vx = ["top_video_url", "top_video_creator", "top_video_gmv",
          "top_video_views", "top_video_posted"]
    df = prod.merge(videos[["product_key"] + vc + vx], on="product_key", how="left")
    df[vc] = df[vc].fillna(0)
    df["top_video_url"] = df["top_video_url"].fillna("")
    df["top_video_creator"] = df["top_video_creator"].fillna("")
    df["top_video_gmv"] = df["top_video_gmv"].fillna(0)
    df["top_video_views"] = df["top_video_views"].fillna(0)
    # 日販 = 30日販売数÷30 (販売数は商品エクスポートの過去30日値)
    daily = df["units"] / 30
    small_hit = df["product_key"].isin(small_keys or set())

    # 新指標: 参画ペース (人/月) = 参画数÷掲載月数 (最低1ヶ月)、1人あたりGMV = 30日売上÷参画数
    # 累積参画数は掲載期間で歪む (1年で150人と1ヶ月で150人は別物)。
    # 高GMVでも参画1000人超なら飽和していて新規の取り分が小さい
    months = ((pd.Timestamp.now() - df["listed_at"]).dt.days / 30).clip(lower=1)
    pace = df["n_creators"] / months                                # 掲載日欠損はNaN→"-"
    gmv_pc = (df["gmv_30d"] / df["n_creators"]).where(df["n_creators"] > 0)

    # バッジ (サンプル承認難易度)。NaNとの比較はFalseになり自動的に非該当
    # 🔰は「参画ペース×成立率×⭐」または「フォロワー少クリエイター動画で直近売上あり」
    c = CONFIG
    has_star = df["recent_video_gmv_7d"] > 0
    is_easy = ((pace >= c["easy_pace"]) & (df["creator_cvr_pct"] >= c["easy_cvr"]) & has_star) | small_hit
    is_gem = ~is_easy & (gmv_pc >= c["gem_gmv_per_creator"]) & (df["creator_cvr_pct"] >= c["gem_cvr"])
    is_own = df["product_name"].fillna("").apply(
        lambda s: any(b in s for b in c["own_sample_brands"]))

    def join_badges(e, g, o, d=False):
        b = []
        if d: b.append("🔥売れ筋！")          # 日販100個以上
        if e: b.append("🔰初心者でも狙いやすい")
        elif g: b.append("💎狙い目（実績者向け）")
        if o: b.append("🎁自社サンプル可")
        return "・".join(b)
    is_hotsale = (daily >= c["hot_badge_daily_units"]) if hot_badges else (daily < 0)
    badge = [join_badges(*t) for t in zip(is_easy, is_gem, is_own, is_hotsale)]

    def tags(r):
        t = []
        if r["is_campaign"]: t.append("🎫キャンペーン中")
        if r["is_seasonal"]: t.append("季節")
        if r["is_yakki"]: t.append("薬機法注意")
        if r["live_share"] >= 0.6: t.append("LIVE向き")
        elif r["live_share"] <= 0.2: t.append("動画向き")
        if r["recent_video_gmv_7d"] > 0 and r["organic_gmv_share"] >= 0.7:
            t.append("オーガニック")
        elif r["recent_video_gmv_7d"] > 0 and r["organic_gmv_share"] <= 0.3:
            t.append("広告主導")
        return "・".join(t)

    major = df["category"].astype(str).str.split(">").str[0].str.strip()
    out = pd.DataFrame({
        "おすすめ": has_star.map({True: "⭐", False: ""}),
        "バッジ": badge,
        "商品名": df["product_name"].str.slice(0, 50),
        "ジャンル": major.map(lambda x: CONFIG["genre_map"].get(x, "その他")),
        "大分類": major,
        "カテゴリ": df["category"].astype(str).str.split(">").str[-1].str.strip(),
        "30日売上": df["gmv_30d"].map(fmt_money),
        "成長率": df["growth_pct"].map(lambda v: f"{v:+.0f}%"),
        "直近7日動画売上": df["recent_video_gmv_7d"].map(fmt_money),
        "直近7日動画本数": df["n_videos_7d"].astype(int),
        "日販": daily.round(1),
        "販売件数": df["units"].astype(int).map(lambda v: f"{v/10000:.1f}万件" if v >= 10000 else f"{v:,}件"),
        "単価": df["avg_price"].map(fmt_money),
        "報酬目安/件": (df["avg_price"] * df["commission_pct"] / 100).map(
            lambda v: f"約{v:,.0f}円" if v > 0 else "-"),
        "報酬率": df["commission_pct"].map(lambda v: f"{v:.0f}%" if v else "-"),
        "参画クリエイター数": df["n_creators"].astype(int),
        "参画ペース": pace.map(lambda v: f"{v:.0f}人/月" if v == v else "-"),
        "1人あたりGMV": gmv_pc.map(lambda v: fmt_money(v) if v == v else "-"),
        "成立率": df["creator_cvr_pct"].map(lambda v: f"{v:.0f}%"),
        "評価": df["rating"],
        "タグ": df.apply(tags, axis=1),
        # LIVE売上÷(LIVE+動画売上)。内訳が無い商品は空 (サイトの比率バー用)
        "LIVE比率": df.apply(lambda r: round(float(r["live_share"]) * 100)
                           if (r.get("live_gmv", 0) + r.get("video_gmv_30d", 0)) > 0 else "", axis=1),
        "掲載日": df["listed_at"].dt.strftime("%Y-%m-%d"),
        "商品リンク": df["tiktok_link"],
        "商品ID": df["tiktok_link"].astype(str).str.extract(r"/product/(\d+)")[0].fillna(""),
        "動画URL": df["top_video_url"],
        "動画投稿者": df["top_video_creator"],
        "動画売上": df["top_video_gmv"].map(fmt_money),
        "動画再生数": df["top_video_views"].map(lambda v: f"{v/10000:.1f}万" if v >= 10000 else f"{v:,.0f}"),
        "動画投稿日": pd.to_datetime(df["top_video_posted"], errors="coerce").dt.strftime("%Y-%m-%d").fillna(""),
        "再現ガイド": "",
        "枠": "売れ筋",
        "画像": df["image_link"],
        "画像alt": df["image_link_alt"],
        "_gmv": df["gmv_30d"],
        "_growth": df["growth_pct"],
        "_listed": df["listed_at"],
        "_cvr": df["creator_cvr_pct"],
        "_gmv_pc": gmv_pc,
    })
    return out


# ============================================================
# Excel画像埋め込み
# ============================================================
IMG_CACHE = ".img_cache"
THUMB_PX = 72          # サムネイル一辺 (px)
ROW_PT = 58            # 行高 (pt) ≒ 76px

def _fetch_thumb(url: str) -> str | None:
    """画像をDL→サムネイル化してキャッシュ。失敗時None"""
    import hashlib
    from PIL import Image as PILImage
    os.makedirs(IMG_CACHE, exist_ok=True)
    key = hashlib.md5(url.encode()).hexdigest()
    path = os.path.join(IMG_CACHE, f"{key}.png")
    if os.path.exists(path):
        return path
    headers = {
        "User-Agent": ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                       "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"),
        "Accept": "image/webp,image/png,image/*,*/*;q=0.8",
        "Referer": "https://www.kalodata.com/",
    }
    try:
        r = requests.get(url, timeout=10, headers=headers)
        r.raise_for_status()
        if "image" not in r.headers.get("Content-Type", ""):
            raise ValueError(f"not an image: {r.headers.get('Content-Type')}")
        from io import BytesIO
        im = PILImage.open(BytesIO(r.content)).convert("RGB")
        im.thumbnail((THUMB_PX, THUMB_PX))
        im.save(path, "PNG")
        return path
    except Exception as e:
        print(f"[warn] 画像取得失敗: {url[:60]}... ({e})")
        return None


def embed_images(xlsx_path: str, sheet_names: list[str]):
    """各シートの「画像」列(URL)を実画像に置き換えて埋め込む"""
    from openpyxl import load_workbook
    from openpyxl.drawing.image import Image as XLImage
    from openpyxl.utils import get_column_letter

    wb = load_workbook(xlsx_path)
    for sn in sheet_names:
        if sn not in wb.sheetnames:
            continue
        ws = wb[sn]
        headers = {c.value: i + 1 for i, c in enumerate(ws[1])}
        img_col = headers.get("画像")
        if not img_col:
            continue
        col_letter = get_column_letter(img_col)
        ws.column_dimensions[col_letter].width = 11
        n_ok = 0
        for row in range(2, ws.max_row + 1):
            cell = ws.cell(row=row, column=img_col)
            url = cell.value
            if not (isinstance(url, str) and url.startswith("http")):
                continue
            path = _fetch_thumb(url)
            if not path:
                alt_col = headers.get("画像alt")
                alt = ws.cell(row=row, column=alt_col).value if alt_col else None
                if isinstance(alt, str) and alt.startswith("http") and alt != url:
                    path = _fetch_thumb(alt)
            if path:
                cell.value = None      # 取得成功時のみURLを消して画像に置き換え
                img = XLImage(path)
                img.anchor = f"{col_letter}{row}"
                ws.add_image(img)
                ws.row_dimensions[row].height = ROW_PT
                n_ok += 1
            # 失敗時はURLをそのまま残す (クリックで画像を開ける)
        print(f"[info] {sn}: 画像 {n_ok}件 埋め込み")
    wb.save(xlsx_path)


def make_embed(r, kind: str) -> dict:
    """Webカード (report_html._card) と同じ情報構成にする:
    ⭐/バッジ → 商品名 → 30日売上・単価・報酬率の3項目 → タグ。
    販売件数・成立率・参画数・報酬目安・成長率・掲載日などの詳細指標は
    Webに出さない方針なのでDiscordにも出さない (Excel/data JSONにのみ残す)"""
    color = 0xE74C3C if kind == "hot" else 0x2ECC71
    desc = []
    badges = str(r.get("バッジ") or "")
    if badges:
        desc.append(badges.replace("・", "　"))       # Webのピル行に相当
    if r.get("枠") == "シート":   # 🚀新商品 (スプレッドシート): 報酬率は無い
        desc.append(f"{r['売上ラベル']} **{r['30日売上']}**｜単価 {r['単価']}｜成長率 {r['成長率']}")
    else:
        desc.append(f"30日売上 **{r['30日売上']}**｜単価 {r['単価']}｜報酬率※ **{r['報酬率']}**")
    if r["タグ"]:
        desc.append(f"🏷️ {r['タグ']}")
    star = "⭐ " if r.get("おすすめ") == "⭐" and kind == "hot" else ""
    embed = {
        "title": (star + str(r["商品名"]))[:100],
        "url": r["商品リンク"] if isinstance(r["商品リンク"], str) and r["商品リンク"].startswith("http") else None,
        "description": "\n".join(desc),
        "color": color,
    }
    if isinstance(r["画像"], str) and r["画像"].startswith("http"):
        embed["thumbnail"] = {"url": r["画像"]}
    return {k: v for k, v in embed.items() if v is not None}


def discord_header(today: str) -> str:
    """Discord冒頭メッセージ。バッジ凡例 + サイトへの導線 (URL・合言葉の入手先)"""
    site = CONFIG.get("site_url", "") or ""
    line = CONFIG.get("line_add_url", "") or ""
    nav = ""
    if site:
        nav = (f"\n**▼ 全件はこちら（毎週更新）**\n"
               f"🔥 売れ筋（ジャンル別の全件）\n{site}\n")
        # Discordは登録済みクリエイターのみのチャンネルなので合言葉を直接記載する
        if CONFIG.get("site_passcode"):
            nav += (f"🔑 合言葉： **{CONFIG['site_passcode']}**\n"
                    f"-# 初回のみ入力が必要です（一度入れれば以降そのまま見られます）\n")
    return (
        f"# 📦 今週のおすすめ商品（{today}更新）\n"
        f"⭐ **今週売れてる**＝直近7日も動画で売れている（今から乗っても間に合う）\n"
        f"🔰 **初心者でも狙いやすい**＝承認ペースが速く成立率も高い、"
        f"またはフォロワーの少ないクリエイターでも売れている実績あり\n"
        f"🎁 **自社サンプル可**＝弊社経由でサンプルを渡せる商品（実績ゼロでもまずここから）\n"
        f"🔥 **売れ筋！**＝1日100個以上売れている商品\n"
        f"💎 **狙い目（実績者向け）**＝1人あたりの取り分が大きいが、承認には実績や投稿数が必要\n"
        f"{nav}"
        f"-# ※報酬率は取得時点の参考値です。実際の料率は各案件のアフィリエイトセンターで必ず確認してください\n"
        f"-# ⚠️ 薬機法注意タグの商品は投稿前に表現チェック相談へ")


def discord_footer() -> str:
    """末尾メッセージ (再度サイトへ誘導)"""
    site = CONFIG.get("site_url", "") or ""
    if not site:
        return ""
    return (f"-# ここに載せているのは各ジャンルの上位数件です。\n"
            f"**全件・ショップ別・タイムセール依頼はサイトから** 👉 {site}")


def post_discord_embeds(hot, new_tbl, webhook, top_per_cat, preview_path: str | None = None):
    """preview_path を渡すと送信せず、投稿予定の内容をテキストに書き出す"""
    import time
    preview_lines = []

    def send(content=None, embeds=None):
        if preview_path is not None:
            if content:
                preview_lines.append(content)
            for e in embeds or []:
                preview_lines.append(
                    f"　┌ {e.get('title','')}\n"
                    + "\n".join("　│ " + l for l in e.get("description", "").split("\n"))
                    + (f"\n　└ 🔗 {e['url']}" if e.get("url") else "\n　└"))
            preview_lines.append("")
            return
        payload = {}
        if content: payload["content"] = content
        if embeds: payload["embeds"] = embeds
        # Discord Webhookはレート制限が厳しい(概ね5リクエスト/2秒)ため、
        # 429はRetry-Afterに従って再試行し、送信間隔も空ける
        for _ in range(5):
            r = requests.post(webhook, json=payload, timeout=15)
            if r.status_code != 429:
                r.raise_for_status()
                time.sleep(0.6)
                return
            try:
                wait = float(r.headers.get("Retry-After") or r.json().get("retry_after", 2))
            except Exception:
                wait = 2.0
            time.sleep(wait + 0.5)
        r.raise_for_status()

    # 冒頭のバッジ凡例はWebの「自分に合う商品の選び方」ガイドとフッター注記に合わせる
    today = dt.date.today().strftime("%m/%d")
    send(content=discord_header(today))
    for label, tbl, kind in [("🔥 売れ筋", hot, "hot"), ("🚀 新商品", new_tbl, "challenge")]:
        if tbl is None or tbl.empty:   # 新商品は 2026-11-16 から載せない (空なら何も出さない)
            continue
        for cat, g in tbl.groupby("ジャンル", sort=False):
            g = g.head(top_per_cat)
            embeds = [make_embed(r, kind) for _, r in g.iterrows()]
            # Discordは1メッセージ10 embedまで
            for i in range(0, len(embeds), 10):
                head = f"## {label}｜▼ {cat}" if i == 0 else None
                send(content=head, embeds=embeds[i:i+10])
    foot = discord_footer()
    if foot:
        send(content=foot)
    if preview_path is not None:
        with open(preview_path, "w", encoding="utf-8") as f:
            f.write("\n".join(preview_lines))


def autodetect_inputs(input_dir: str):
    """input_dir のKalodataエクスポートを自動判別して
    (売れ筋, 新商品orNone, 動画, フォロワー少動画orNone) を返す。判別できなければエラーで停止。
    - Kalodata_Product_* ×1: 売れ筋のみ (2026-11-16〜 新商品は載せない)
    - Kalodata_Product_*.xlsx ×2: 「アップロード時間」が全行45日以内の方が新商品
    - Kalodata_Video_*.xlsx ×1〜2: 2つある場合は行数が多い方が通常動画、少ない方がフォロワー少動画"""
    import glob
    def find(kind):
        hits = []
        for ext in INPUT_EXTS:
            hits += glob.glob(os.path.join(input_dir, f"Kalodata_{kind}_*{ext}"))
        return sorted(hits)
    prods, vids = find("Product"), find("Video")
    if not 1 <= len(prods) <= 2:
        sys.exit(f"[error] --auto: {input_dir} に Kalodata_Product_* が1〜2ファイル必要です "
                 f"(検出 {len(prods)}件: {prods})")
    if not 1 <= len(vids) <= 2:
        sys.exit(f"[error] --auto: {input_dir} に Kalodata_Video_* が1〜2ファイル必要です "
                 f"(検出 {len(vids)}件: {vids})")

    def all_recent(path: str, days: int = 45) -> bool:
        df = read_table(path)
        # 掲載日の列名はエクスポートの版で変わる (アップロード時間 → 登録日)
        col = find_col(df, ["アップロード時間", "登録日", "掲載日"])
        if col is None:
            sys.exit(f"[error] --auto: {path} に掲載日の列 "
                     f"(アップロード時間 / 登録日 / 掲載日) がありません。"
                     f"検出された列: {list(df.columns)}")
        ts = pd.to_datetime(df[col], errors="coerce").dropna()
        if ts.empty:
            sys.exit(f"[error] --auto: {path} の「{col}」を日付として読めません")
        return bool((ts >= pd.Timestamp.now() - pd.Timedelta(days=days)).all())

    recent = [all_recent(p) for p in prods] if len(prods) == 2 else None
    if recent is None:
        hot_f, new_f = prods[0], None
    elif recent == [True, False]:
        new_f, hot_f = prods
    elif recent == [False, True]:
        hot_f, new_f = prods
    else:
        sys.exit("[error] --auto: 商品2ファイルの売れ筋/新商品を判別できません "
                 f"(全行45日以内フラグ: {dict(zip(prods, recent))})。"
                 "--products/--new を明示指定してください")

    if len(vids) == 2:
        dfs = [read_table(v) for v in vids]
        rows = [len(d) for d in dfs]
        if rows[0] != rows[1]:
            bigger = 0 if rows[0] > rows[1] else 1
        else:
            # 同じ件数でエクスポートされた場合 (例: 100件×2) は行数で判別できないので、
            # 動画GMVの中央値で判別する。どちらも売上高降順の上位N件なので、
            # フォロワー少クリエイターに絞った方が必ず低くなる
            meds = []
            for v, d in zip(vids, dfs):
                col = find_col_prefix(d, "取引金額")
                if col is None:
                    sys.exit(f"[error] --auto: {v} に「取引金額」列がありません。"
                             "--videos/--videos-small を明示指定してください")
                meds.append(pd.to_numeric(d[col], errors="coerce").median())
            if not (meds[0] > meds[1]) and not (meds[1] > meds[0]):
                sys.exit(f"[error] --auto: 動画2ファイルを行数({rows[0]}件)でもGMV中央値でも"
                         "判別できません。--videos/--videos-small を明示指定してください")
            bigger = 0 if meds[0] > meds[1] else 1
            print(f"[info] --auto: 動画2ファイルが同じ行数({rows[0]}件)のため"
                  f"GMV中央値で判別しました ({meds[0]:,.0f} / {meds[1]:,.0f})")
        main_v, small_v = vids[bigger], vids[1 - bigger]
    else:
        main_v, small_v = vids[0], None

    print(f"[info] --auto判別: 売れ筋={hot_f} / 新商品={new_f or 'なし'} / 動画={main_v}"
          + (f" / フォロワー少動画={small_v}" if small_v else ""))
    return hot_f, new_f, main_v, small_v


def load_video_guides(path: str = "input/video_guides.json") -> dict:
    """一番売れてる動画の再現ガイド (週次でClaudeセッションが作る任意ファイル)。
    形式: {"<商品ID>": {"video_url": "...", "creator": "...", "guide": "改行区切りの本文"}}
    video_url / creator は省略可 (省略時は動画エクスポートから自動で選んだ動画を使う)。
    video_url で動画を差し替えたときは video_gmv / video_views (例 "155万円" / "107.7万") も書く。
    書かないと、元の動画の売上・再生数が残る
    ファイルがなければ空 = 🎬リンクだけ表示し、再現ガイドは出さない"""
    import json
    if not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def apply_video_guides(tbl: pd.DataFrame, guides: dict) -> pd.DataFrame:
    if not guides:
        return tbl
    tbl = tbl.copy()
    for i, pid in zip(tbl.index, tbl["商品ID"]):
        g = guides.get(str(pid))
        if not g:
            continue
        if g.get("video_url"):
            tbl.at[i, "動画URL"] = g["video_url"]
        if g.get("creator"):
            tbl.at[i, "動画投稿者"] = g["creator"]
        # 動画を差し替えたときは、売上・再生数も差し替え先の数字にする (表示用の文字列)
        if g.get("video_gmv"):
            tbl.at[i, "動画売上"] = g["video_gmv"]
        if g.get("video_views"):
            tbl.at[i, "動画再生数"] = g["video_views"]
        tbl.at[i, "再現ガイド"] = str(g.get("guide", ""))
    return tbl


def build_tap_rows(hot: pd.DataFrame, tap_rows: list[dict]) -> pd.DataFrame:
    """自社TAP取扱商品を、売れ筋に載った商品を除いて売れ筋と同じ列で返す (保険枠)。
    売れ行き・日販の基準は適用しない。各ジャンルの末尾に付けるのは呼び出し側。
    リンクはTAPのアフィリエイトリンク、🎁自社サンプル可を付ける"""
    from weekly_picks import norm_name, product_image_url
    if not CONFIG.get("tap_append") or not tap_rows:
        return hot.iloc[0:0]
    have_ids = set(hot["商品ID"].astype(str))
    have_keys = {norm_name(str(n)) for n in hot["商品名"]}
    rows = []
    for r in tap_rows:
        pid = str(r.get("商品ID", "")).strip()
        name = str(r.get("商品名", ""))
        if (pid and pid in have_ids) or norm_name(name) in have_keys:
            continue
        cat = str(r.get("カテゴリ", ""))
        try:
            rate = float(str(r.get("報酬率", "")).replace("%", "").strip())
        except ValueError:
            rate = None
        img = str(r.get("画像", "")).strip()
        if img and not img.startswith(("http", "/")):
            img = "/" + img
        if not img or (img.startswith("/") and not os.path.exists(img.lstrip("/"))):
            img = product_image_url(f"/product/{pid}") if pid else ""
        rows.append({
            "おすすめ": "", "バッジ": "🎁自社サンプル可", "商品名": name[:50],
            "ジャンル": CONFIG["tap_genre_map"].get(cat, "その他"),
            "大分類": cat, "カテゴリ": cat, "30日売上": "-",
            "単価": str(r.get("価格", "")) or "-",
            "報酬率": f"{rate:.0f}%" if rate is not None else "-",
            "タグ": "", "商品リンク": r.get("アフィリエイトリンク", ""),
            "画像": img, "商品ID": pid, "枠": "TAP", "_rate": rate or 0,
        })
    if not rows:
        return hot.iloc[0:0]
    t = pd.DataFrame(rows).sort_values("_rate", ascending=False, kind="stable")
    lim = CONFIG.get("tap_append_limit_per_genre")
    if lim:
        t = t.groupby("ジャンル", sort=False).head(lim)
    t = t.drop(columns=["_rate"])
    for col in hot.columns:                 # 売れ筋にしかない列は空/"-"で埋める
        if col not in t.columns:
            t[col] = "" if col in ("動画URL", "動画投稿者", "再現ガイド") else "-"
    return t[hot.columns]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--auto", metavar="DIR", default=None,
                    help="指定ディレクトリのKalodataエクスポートを自動判別 "
                         "(--products/--new/--videos/--videos-small の代わり)")
    ap.add_argument("--products", default=None)
    ap.add_argument("--new", default=None)
    ap.add_argument("--new-sheet", default=None,
                    help="🚀新商品をスプレッドシートから作る (sheet_new.py fetch の CSV)。--auto なら input/Sheet_New_*.csv を自動で使う")
    ap.add_argument("--videos", default=None)
    ap.add_argument("--videos-small", default=None,
                    help="フォロワー少クリエイターの上位動画エクスポート (🔰判定の実証データ、任意)")
    ap.add_argument("--out", default=None)
    ap.add_argument("--post", action="store_true", help="Discordにembed形式で投稿")
    ap.add_argument("--preview-post", metavar="PATH", nargs="?", const="discord_preview.txt",
                    help="Discordに送らず、投稿予定の内容をテキストに書き出して確認する")
    ap.add_argument("--webhook", default=os.environ.get("DISCORD_WEBHOOK_URL", ""))
    ap.add_argument("--top-per-cat", type=int, default=5,
                    help="Discord投稿時の1カテゴリあたり上限件数")
    ap.add_argument("--images", action="store_true",
                    help="商品画像をダウンロードしてExcelに埋め込む")
    ap.add_argument("--html", action="store_true",
                    help="画像付きHTMLレポートも出力する")
    ap.add_argument("--html-embed", action="store_true",
                    help="画像をbase64でHTML内に埋め込む (どこで開いても表示される自己完結版)")
    ap.add_argument("--no-archive", action="store_true",
                    help="archive/<日付>/ スナップショットと data/<日付>.json を保存しない")
    args = ap.parse_args()

    if args.auto:
        args.products, args.new, args.videos, args.videos_small = autodetect_inputs(args.auto)
        if not args.new_sheet:
            from sheet_new import latest_csv
            args.new_sheet = latest_csv(args.auto)
    elif not (args.products and args.videos):
        ap.error("--products/--videos (--new は任意) を指定するか --auto <DIR> を使ってください")

    videos = load_videos(args.videos)
    small_keys = set()
    if args.videos_small:
        vs = load_videos(args.videos_small)
        small_keys = set(vs.loc[vs["recent_video_gmv_7d"] > 0, "product_key"])
        print(f"[info] フォロワー少動画: 商品{len(small_keys)}件を🔰判定に使用")
    prod_main = tag_and_filter(load_products(args.products))
    prod_main = prod_main[prod_main["n_creators"] > CONFIG["hot_min_creators"]]  # 売れ筋のみ: 低参画=専売疑いを除外
    # 売れ筋: 日販(=30日販売数÷30)が基準以上のみ (2026-10-26 ユーザー指示: 1日30個以上)
    n_before = len(prod_main)
    prod_main = prod_main[prod_main["units"] / 30 >= CONFIG["hot_min_daily_units"]]
    print(f"[info] 日販{CONFIG['hot_min_daily_units']}個以上: {n_before}件 → {len(prod_main)}件")
    hot = build_table(prod_main, videos, small_keys, hot_badges=True)
    # 新商品は 2026-11-16 から Kalodata では作らない (ユーザー指示)。
    # 2026-11-24〜 スプレッドシート「商品選定リスト」の14タブをそのまま載せる (sheet_new.py。足切り・並べ替えなし)
    if args.new_sheet:
        from sheet_new import load_sheet_new
        new_tbl = load_sheet_new(args.new_sheet, list(hot.columns))
        print(f"[info] 新商品 (スプレッドシート {os.path.basename(args.new_sheet)}): {len(new_tbl)}件")
    elif args.new:
        prod_new = tag_and_filter(load_products(args.new))
        # 新商品: 成長率マイナスと参画3人以下を除外
        prod_new = prod_new[(prod_new["growth_pct"] >= CONFIG["challenge_min_growth"])
                            & (prod_new["n_creators"] > CONFIG["challenge_min_creators"])]
        # 新商品: 掲載日数以内(データにあれば適用)
        new_tbl = build_table(prod_new, videos, small_keys)
        cutoff = pd.Timestamp.now() - pd.Timedelta(days=CONFIG["challenge_max_listed_days"])
        recent_mask = new_tbl["_listed"] >= cutoff
        if recent_mask.any():
            new_tbl = new_tbl[recent_mask]
    else:
        new_tbl = hot.iloc[0:0].copy()

    # 並び順: ジャンル固定順 → ⭐(直近7日動画売上あり)優先 → 乗りやすさ順。
    # 乗りやすさ = 成立率のパーセンタイル + 1人あたりGMVのパーセンタイル
    # (売上高順は廃止: 高GMVでも飽和商品は新規の取り分が小さい)
    genre_pos = {g: i for i, g in enumerate(CONFIG["genre_order"])}
    hot["_genre"] = hot["ジャンル"].map(genre_pos)
    hot["_star"] = (hot["おすすめ"] == "⭐").astype(int)
    hot["_ride"] = pct_rank(hot["_cvr"].fillna(0)) + pct_rank(hot["_gmv_pc"].fillna(0))
    hot = hot.sort_values(["_genre", "_star", "_ride"],
                          ascending=[True, False, False], kind="stable")
    hot = hot.groupby("ジャンル", sort=False).head(CONFIG["per_genre_limit"])
    # 新商品は件数制限なし・同じジャンル構成で成長率順のまま (スプレッドシートのときはシートの並びのまま)
    if not args.new_sheet:
        new_tbl["_genre"] = new_tbl["ジャンル"].map(genre_pos)
        new_tbl = new_tbl.sort_values(["_genre", "_growth"],
                                      ascending=[True, False], kind="stable")

    drop = ["_gmv", "_growth", "_listed", "_cvr", "_gmv_pc", "_genre", "_star", "_ride"]
    hot_gmv_raw = hot["_gmv"]
    hot = hot.drop(columns=drop)
    new_tbl = new_tbl.drop(columns=[c for c in drop if c in new_tbl.columns])

    # 案件リストと突合して一致商品のリンク差し替え + 🎁付与。
    # TAP一覧 (tap_list.csv) を先に見るので、🤝タブに載っている商品は
    # 必ずそのTAP案件のアフィリエイトリンクに揃う
    tap_rows = load_tap_list()
    own_rows = load_own_list()
    sources = [("TAP一覧", *index_own_rows(tap_rows)),
               ("自社案件リスト", *index_own_rows(own_rows))]
    hot, n_hot = apply_own_list(hot, sources)
    new_tbl, n_new = apply_own_list(new_tbl, sources)
    # 一番売れてる動画の再現ガイド (任意ファイル input/video_guides.json)
    guides = load_video_guides()
    hot = apply_video_guides(hot, guides)
    new_tbl = apply_video_guides(new_tbl, guides)
    n_guide = int((hot["再現ガイド"] != "").sum())
    # 保険枠: 自社TAP取扱商品を各ジャンルの末尾に追記 (売れ筋に載った商品は除く)
    hot_core = hot                          # TAP追記前 (ジャンルサマリー用。indexがhot_gmv_rawと対応)
    tap_extra = build_tap_rows(hot, tap_rows)
    if len(tap_extra):
        hot = pd.concat([hot, tap_extra], ignore_index=True)
        hot["_g"] = hot["ジャンル"].map(genre_pos).fillna(len(genre_pos))
        hot["_t"] = (hot["枠"] == "TAP").astype(int)
        hot = (hot.sort_values(["_g", "_t"], kind="stable")
                  .drop(columns=["_g", "_t"]).reset_index(drop=True))
    hot_main = hot[hot["枠"] != "TAP"]
    print(f"[info] 売れ筋 {len(hot_main)}件 (🔥売れ筋！{int(hot_main['バッジ'].str.contains('🔥').sum())}件) / "
          f"各ジャンル末尾のTAP取扱 {len(tap_extra)}件 / 再現ガイド {n_guide}件")
    for label, total in (("TAP一覧", len(tap_rows)), ("自社案件リスト", len(own_rows)),
                         ("手動指定", len(CONFIG.get("own_overrides", {})))):
        if total:
            print(f"[info] {label} {total}件 / リンク差替 "
                  f"売れ筋{n_hot.get(label, 0)}件・新商品{n_new.get(label, 0)}件")

    # ジャンルサマリー (件数と売上合計)
    def cat_summary(tbl, gmv_raw):
        s = tbl.copy()
        s["_g"] = gmv_raw.loc[s.index]
        agg = (s.groupby("ジャンル", sort=False)
                .agg(商品数=("商品名", "count"), 合計30日売上=("_g", "sum")))
        agg["合計30日売上"] = agg["合計30日売上"].map(fmt_money)
        return agg.reset_index()

    out_path = args.out or f"weekly_data_{dt.date.today():%Y%m%d}.xlsx"
    with pd.ExcelWriter(out_path, engine="openpyxl") as w:
        cat_summary(hot_core, hot_gmv_raw).to_excel(w, sheet_name="カテゴリ別サマリー", index=False)
        hot.to_excel(w, sheet_name="売れ筋候補", index=False)
        new_tbl.to_excel(w, sheet_name="新商品候補", index=False)
        # 列幅調整
        for ws in w.book.worksheets:
            for col_cells in ws.columns:
                width = max(len(str(c.value)) for c in col_cells if c.value) + 2
                ws.column_dimensions[col_cells[0].column_letter].width = min(width, 50)

    print(f"[info] 売れ筋候補 {len(hot_main)}件 (+TAP取扱{len(tap_extra)}件) / 新商品候補 {len(new_tbl)}件 → {out_path}")

    if args.images:
        embed_images(out_path, ["売れ筋候補", "新商品候補"])

    if args.html or args.html_embed:
        from report_html import write_site, archive_site
        site_dir = "weekly_site"
        write_site(hot, new_tbl, site_dir, embed=args.html_embed, own_rows=own_rows)
        print(f"[info] Webサイト出力: {site_dir}/index.html (売れ筋), "
              f"{site_dir}/challenge.html (新商品)"
              + (" [画像埋め込み版]" if args.html_embed else ""))
        if not args.no_archive:
            arch_dir = archive_site(hot, new_tbl, root_dir=".", own_rows=own_rows)
            print(f"[info] アーカイブ保存: {arch_dir}/ と data/*.json "
                  f"(archive/ data/ もコミット対象)")

    # コンソール確認用の詳細ダンプ (件数・突合の目視確認向け。Discord投稿の内容とは別物で、
    # Discordとサイトには30日売上/単価/報酬率の3項目しか出さない)
    today = dt.date.today().strftime("%m/%d")
    lines = [f"# 📦 今週のおすすめ商品データ（{today}｜コンソール確認用）", "",
             "# 🔥 売れ筋候補"]
    for cat, g in hot_main.groupby("ジャンル", sort=False):
        lines += [f"## ▼ {cat}（{len(g)}件）"]
        for _, r in g.iterrows():
            lines += [
                f"**{r['商品名']}**（{r['カテゴリ']}）",
                f"　30日売上 {r['30日売上']}（{r['販売件数']}）｜直近7日動画売上 {r['直近7日動画売上']}（{r['直近7日動画本数']}本）",
                f"　単価 {r['単価']}｜報酬率 {r['報酬率']}→**1件{r['報酬目安/件']}**｜成立率 {r['成立率']}（参画{r['参画クリエイター数']}人）",
                f"　タグ: {r['タグ'] or 'なし'}", ""]
    if len(new_tbl):
        lines += ["# 🚀 新商品候補"]
    for cat, g in new_tbl.groupby("ジャンル", sort=False):
        lines += [f"## ▼ {cat}（{len(g)}件）"]
        for _, r in g.iterrows():
            lines += [
                f"**{r['商品名']}**（{r['カテゴリ']}）",
                f"　成長率 {r['成長率']}｜30日売上 {r['30日売上']}｜掲載日 {r['掲載日']}",
                f"　単価 {r['単価']}｜報酬率 {r['報酬率']}｜成立率 {r['成立率']}",
                f"　タグ: {r['タグ'] or 'なし'}", ""]
    print("\n" + "\n".join(lines))

    if args.preview_post:
        post_discord_embeds(hot_main, new_tbl, "", args.top_per_cat,
                            preview_path=args.preview_post)
        print(f"[info] Discord投稿プレビューを書き出しました (送信はしていません): {args.preview_post}")

    if args.post:
        if not args.webhook:
            sys.exit("[error] --webhook または DISCORD_WEBHOOK_URL を設定してください")
        post_discord_embeds(hot_main, new_tbl, args.webhook, args.top_per_cat)
        print("[info] Discordに投稿しました")


if __name__ == "__main__":
    main()
