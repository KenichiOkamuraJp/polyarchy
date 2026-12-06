# deploy/pages — 公開ページ（Cloudflare Pages に置く静的サイト）

> **状態：正典（公開ページの原稿と配置）。**

公式コネクタ化（`docs/公式コネクタ要件.md` §2.4）で求められる **プライバシーポリシー・利用規約・ドキュメント（利用例 3 つ・
e-Stat API クレジット文・サポート連絡先）** の原稿。箱（EC2）とは独立に公開でき、FREEZE 中でも更新できる。

| ファイル | 公開 URL（Pages プロジェクト `polyarchy-docs`・カスタムドメイン `docs.polyarchy.net`＝2026-09-02 移行（旧 `docs.policy-database.com` エイリアスは 2026-09-02 撤去）・予備 URL https://polyarchy-docs.pages.dev/） | 用途 |
|---|---|---|
| `index.html` | `/` | 入口（サービス一覧・各ページへのリンク） |
| `terms.html` | `/terms` | 利用規約（提供範囲・免責・料金は別途・第三者データの条件継承） |
| `privacy.html` | `/privacy` | プライバシーポリシー（Listing 必須・不備は即却下）：捕捉ログの内容・30 日保持・user_hash・第三者提供なし・連絡先 |
| `companies.html` | `/companies` | companies（企業情報DB）のドキュメント：接続方法・ツール・利用例 3 つ・**EDINET の出典と加工の明記（PDL1.0）**・値の見方（連結／単体・売上高が無い会社・遡及修正・会計基準の併記）。**箱で companies を有効にしてから公開する**（先に出すと案内だけが先行する） |
| `deliberations.html` | `/deliberations` | deliberations（審議会議事録DB）のドキュメント：接続方法・ツール 2 本・利用例 3 つ・結果の見方（区分・発言の型・提出者の根拠）・収録範囲・**取得元と利用条件（PDL1.0／第三者の著作物）**。**箱で deliberations を有効にしてから公開する**（2026-10-04 staging で有効化の後に移した） |
| `stats.html` | `/stats` | stats（統計参照DB）のドキュメント：接続方法・ツール・**利用例 3 つ**・**e-Stat API クレジット文**・license の見方・取得元一覧 |
| `intlstats.html` | `/intlstats` | intlstats（海外統計DB）のドキュメント：範囲（国際機関・外国政府の統計。日本の公的統計は stats）・接続方法・ツール（国の指定が必須）・**利用例 3 つ**・値の見方・取得元一覧（IMF・OECD・世界銀行・米 BLS・Eurostat の利用条件と、BLS の API 規約が求める一文）。**原稿は 2026-12-06 に追加＝Pages に出すのは、統計参照DB から海外の系列を外す配布が箱に入ってから**（それまで stats のページは今の公開版のまま＝両方を同時に出す） |
| `foreign.html` | `/foreign` | foreign（海外政策文書DB）のドキュメント：範囲（外国政府・国際機関の政策文書を原語のまま。日本の主体の文書は recommendations・deliberations）・接続方法・ツール 2 本・**利用例**・結果の見方・収録範囲（文書の一覧）・**取得元と利用条件**（主体ごとの区分と条件）。**原稿は 2026-12-06 に追加＝Pages に出すのは、箱で foreign を有効にして接続を確かめてから**（この原稿は、ほかのページの案内・入口・利用規約・プライバシーポリシーにも foreign を足してある＝先に出すと、まだ無いサービスへの案内が全ページに出る） |
| `recommendations.html` | `/recommendations` | recommendations（政策主張DB）のドキュメント：接続方法・ツールの引数と返り値・収録範囲（発行体別文書数・分野タグ 21 分類・帰属の注意）・**利用例 5 つ**・結果の見方・収集する情報・制限・サポート（2026-08-19 claims セッションで作成・2026-08-27 改名） |
| `icons/polyarchy-<サービス>.png`・`.svg` | `/icons/…` | サービスごとのアイコン（512px・同じ印で地色だけ違う）。コネクタのディレクトリの掲載でアイコンの URL に使う（入口の規則で `/mcp` 以外を遮断しているため、サーバのホストからファビコンは取れない＝公開ページに置く・2026-10-10）。★掲載に使っている間は URL を変えない |
| `claims.html` | `/claims` | 旧 URL の転送スタブ（改名 claims → recommendations・2026-08-27）。`/recommendations` へ meta refresh |

## 埋めた値（2026-08-19）
- 運営者＝岡村 健一（個人運営）・連絡先＝kenichi.okamura.jp@gmail.com（サポート＝脆弱性報告窓口兼用）。変える場合は全 HTML のフッタと各ページの連絡先を一括置換。
- 料金＝「別途定める・当面無償」。
- 接続 URL＝**各サービスのページに書く**（2026-10-10〜＝秘密パスなしで公開する構成にしたため。`https://<サービス>.<ドメイン>/mcp`・ログイン必須・初回は登録と確認コード）。それ以前は「ページに書かない＝個別案内（秘密パス込み URL）」だった。★秘密パスありで運用するインスタンスは、URL をページに書かず個別に案内する。料金の書き方は利用規約 6 に揃える（現在は無償・有償化は事前に告知）。

## 配置（Cloudflare Pages・direct upload）＝2026-08-19 初回配置済
トークン＝Keychain `cloudflare-access-token`（Cloudflare Pages:Edit・Account Settings:Read・User Memberships:Read・Zone DNS:Edit ほか）。更新のたびに下を実行：
```bash
# wrangler が無ければ npx で（要 Node）。プロジェクト名 polyarchy-docs・本番ブランチ main。
export CLOUDFLARE_API_TOKEN="$(security find-generic-password -s cloudflare-access-token -w | tr -d '\r\n')" CLOUDFLARE_ACCOUNT_ID=<ACCOUNT_ID>
npx -y wrangler@latest pages deploy deploy/pages --project-name polyarchy-docs --branch main --commit-dirty=true
```
カスタムドメインは API で追加済み（Pages domains＋CNAME `docs` → `polyarchy-docs.pages.dev`・Proxied）。**クリーン URL**：Pages は `terms.html` を `/terms` でも配信する。

## 書き方の規約
- 依存ゼロ（外部 CSS/JS/フォントなし・1 ファイル完結。共通 CSS は各 HTML にインライン＝別ファイルを持たない）。
- 「何を返し・何を返さないか」を書く。誇張しない（値は保証しない・原典で確認）。
- 変更したら `更新日` を書き換える。
