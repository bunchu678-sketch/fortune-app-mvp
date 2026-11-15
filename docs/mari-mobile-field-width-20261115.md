# 先生版：スマホ入力欄の1行幅を統一

2026年11月15日。起点 `a011548da8673682d274d0e0414a5023c0ef3dbc`、専用ブランチ `mari-mobile-field-width-20261115`。

本人は「性別などの1行幅に揃える（スマホで一部だけ横にはみ出す状態を直す）」と確定。姓名・ふりがなの横2列を維持し、生年月日・鑑定日・出生時刻・出生地・性別のスマホ1行配置を維持する。

## 修正

アプリの変更は `fortune-next-app/app/teacher-theme.css` の10行追加だけ。専用先生画面の `data-reading-only="true"` とスマホ用media queryに限定する。

- 入力欄・selectのborder-box、100%幅、論理方向の最小幅0／最大幅100%を明示。
- 日付・時刻だけ `-webkit-appearance:none; appearance:none` とし、ネイティブ装飾による幅の上書きを回避。`type=date/time`、値、イベント、選択機能を変更しない。
- WebKitの日付・時刻の内部表示を左寄せし、内部の不要な最小幅・paddingを解除。
- 各grid列の最小幅を0にする。560px以下は姓名・かな以外を従来どおり1列とし、内容の自然幅で列が広がることを防ぐ。
- selectのネイティブ矢印・選択操作は維持する。文字を縮小したり、画面外を切り取って隠したりしない。

## 根拠と未確認範囲

通常のChromeでは修正前から1行幅に収まっていた。一方、[WebKit不具合301648](https://bugs.webkit.org/show_bug.cgi?id=301648)にはiOSの日付・時刻欄とpaddingによる100%幅の差異が報告されている。[WebKitのiOS描画コード](https://github.com/WebKit/WebKit/blob/main/Source/WebCore/rendering/ios/RenderThemeIOS.mm)には、ネイティブ日付欄へ最小幅とcontent-boxを設定する処理がある。今回のCSSはこの種の上書きを回避する対策である。

本人の端末・OS・実機画像は未取得であるため、端末で発生した原因を完全に特定したとは報告しない。iPhone実機の再確認は必要。

## 検証

Chrome 157.0.8103.78：747項目成功。Windows版WebKit 26.5：691項目成功。4テーマ、320/375/390/430/1440px。合成アカウント・ローカルHTTP・合成DBだけを使用した。

| 画面幅 | 生年月日／鑑定日／時刻／出生地／性別の各幅 | ページ幅 |
| --- | --- | --- |
| 320px | すべて272px | 320px |
| 375px | すべて327px | 375px |
| 390px | すべて342px | 390px |
| 430px | すべて382px | 430px |

- 全スマホ幅で5欄の左右端が1px以内で一致、border-box、横はみ出しなし。姓名・かなは横2列を維持。
- Chromeの入力高は44px。Windows版WebKitのselectはネイティブの51pxで、幅は入力欄と一致する。
- 0001年・9999年、うるう日、00:00／23:59、長い選択値でも値を保持し、横はみ出しなし。
- 鑑定を実行し、出生時刻あり／不明のAPI結果全体は既存の同じ合成入力と完全一致。
- 命式表の全見出し・全30セル・空亡・非スクロール表示を維持。正式キーワード等のNode既存92件も成功。
- 博士版の390/1440px入力寸法一致、相談内容維持。ローカル管理者API正常。専用先生CSSが他画面へ適用されないことを確認。
- production build、TypeScript型検査成功。依存・lockfile・JS/TSX・計算・API・認証・DBは無変更。大規模計算試験は再実行していない。
- 最初のWebKit試験はReact初期化前に入力したためログイン待ちで停止。試験側だけで初期化通信を待つよう直し、成功した。認証コードは変更していない。

**Windows版WebKitは日付・時刻をtext fallbackで表示するため、691項目成功をiOSのネイティブ日付ピッカー実機試験の成功とは扱わない。** Chromeではdate/time型と値を確認した。

## 証跡と反映

開発元 `outputs/mari-mobile-field-width-20261115/{chrome,webkit}/` に4テーマの画面・寸法・native-controls.json・合成計算結果・result.jsonを保存。途中の失敗記録も保全し、最終 `result.json` と区別する。検証補助は開発元 `research/run_mari_field_width_{fixture,ui}_20261115.{py,cjs}`。

共通AGENTS→プロジェクトAGENTS、最新引継ぎ、Next.js同梱CSSガイド、Notion有効・本人確認済みの人数方針を確認。矛盾なし、Notion編集なし。Next.js自動生成型ファイルの変更は戻し、差分に混ぜない。

本番配備の継続中に受けた追加修正として、先生Webだけの反映を準備する。旧成果物・旧承認を新候補に流用しない。管理者APIの既存障害は本人指示どおり別件。配備の実施結果は開発元の別記録に保存し、本人の実機表示確認と機械検査を区別する。
