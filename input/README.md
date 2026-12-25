# input/ — Kalodataエクスポート置き場

ここに毎週のKalodataエクスポート3〜4ファイルを置いてコミット&プッシュすると、
GitHub Actions (`.github/workflows/weekly.yml`) が **プレビューだけ** を自動生成する
(`/preview/` で確認可。本番ページとDiscordはまだ更新されない)。

- `Kalodata_Product_*.xlsx` ×2 (売れ筋/新商品は「アップロード時間」で自動判別)
- `Kalodata_Video_*.xlsx` ×1〜2 (2つある場合は行数が多い方が通常動画。
  同じ件数でエクスポートした週は行数で判別できないため、GMV中央値が低い方を
  フォロワー少動画とみなす)

翌週は古いファイルを削除して新しいエクスポートに置き換えること。

## 公開の流れ (2段階)

1. ここにエクスポートをプッシュ → プレビューが `https://<Vercelドメイン>/preview/` に生成される
2. プレビューを確認してOKなら、Actionsタブ「Weekly Picks」→ **Run workflow** を実行
   → 本番ページ更新 (Vercelデプロイ) + Discord投稿 + アーカイブ保存が行われる

Actionsの自動トリガーは `input/**` 配下の変更のみ。コミットメッセージに `[skip ci]` を
含めるとプレビュー生成をスキップできる。

2026-09-07 分から 🎁自社サンプル可 の個別例外は `CONFIG["own_overrides"]` (商品ID→指定) で管理する。
案件リストのCSVはGoogleシートのスナップショットなので直接編集しないこと。

2026-10-27: 商品画像は `product_images.json` (商品ID→画像URL、TikTok商品ページの og:image) を最優先で使う。
CSVの「画像リンク」の img.kalocdn.com/tiktok.product/<ID>/cover.png は実在しないURLなので無視する。
2026-10-27: 画像が取れない商品は Kalodata詳細ページ (kalodata.com/product/detail?id=<ID>) の商品画像 (img.kalocdn.com/tiktok.product.images/...) を使う。
(画像対応表を再反映するため再生成)
2026-10-27: NewTrend商品一覧タブを非表示にしたため、プレビュー再生成
2026-10-30: 新規掲載商品の画像50件を Kalodata の cover.png からダウンロードして product-images/kalodata/ に置いたため、プレビュー再生成
- 2026-11-16 商品画像21件を追加（プレビュー作り直し）
- 2026-11-20 画像追加
- 2026-11-27 商品画像120件を追加（プレビュー作り直し）
- 2026-12-04 画像追加
- 2026-12-04 画像追加2
- 2026-12-18 画像追加
- 画像追加2
- 2026-12-18 売れ筋カードにLIVE/動画の売上比率バーを追加
- 2026-12-18 比率バーは12-22以降の生成から表示(日付で切替)
- 2026-12-25 画像追加
