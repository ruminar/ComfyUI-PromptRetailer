# PromptRetailer

ComfyUI の外部プロンプトを照合し、JSON 定義に従って条件付き抽選を行うカスタムノードです。

1. このリポジトリを ComfyUI の `custom_nodes/ComfyUI-PromptRetailer` に置きます。ジョブの開始・終了フックがある ComfyUI が必要です。未対応の環境では `SNAPSHOT_UNAVAILABLE` を返します。
2. PromptWholesaler で定義を配置するか、試用時は `contract/anima_example.json` を `data/definitions/anima_example.json` にコピーします。
3. **PromptRetailer Engine** で `anima_example` を指定し、`result` を必要な数の **PromptRetailer Selector** につなぎます。サンプルのカテゴリ ID は `location`、`pose`、`support_object` です。
4. `pose` をキャラクター側へ、`location` と `support_object` を StringJoinTools 等で連結して背景側へ配線します。外部ノードを Engine に接続した場合は、`external_raw` もワークフローの必要な経路に接続します。Selector が返す文字列は追加分です。

定義はジョブ開始時の版に固定します。Engine はジョブごとに抽選します。既定の `continue` は外部指定と成立した分類群を使って継続し、開発用の `strict` は不成立を ComfyUI のエラーとして報告します。詳細は Engine の `diagnostics` 出力で確認できます。

## 連携契約

[`definition.schema.json`](contract/definition.schema.json) と [サンプル定義](contract/anima_example.json) が実行用 JSON の正本です。契約を変更するときは PromptWholesaler 側の同名ファイルも更新してください。語彙収集と配置定義はローカルの `data/` に保存します。

単体テストはリポジトリ直下で `python -B -m unittest discover -s tests -v` を実行します。
