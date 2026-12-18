# PyMaiML 汎用データコンテナ単体テスト

## 概要

`汎用データコンテナ単体テストケース_base64追加版.xlsx`（1,446件）をそのまま読み込み、
1行＝1テストとして pytest で実行するテストコードです。ケースの値（XML断片・期待結果）は
コードに持たず、Excel を唯一の正としています。Excel を更新すれば、そのまま追随します。

| 分類（G列の先頭） | 件数 | 何を確認するか |
|---|---|---|
| XSD | 1,085 | 断片が同梱スキーマで妥当（OK）か拒否（NG）か |
| SDK往復／SDK読み込み | 344 | `loads → Domain → dumps → loads` で型・値・属性・構造が保たれるか |
| SDK読み込み（異常系） | 14 | `loads` が不正入力を拒否するか |
| SDK出力／SDK出力（異常系） | 3 | Domain で値を設定して `dumps` したときの出力 |

実行後は J列「実施結果」を記入した Excel と、ケースごとの理由付き CSV を出力できます。

## 使い方

```bash
pip install pymaiml==1.0.0 pytest openpyxl
cd tests_container
python -m pytest -q                                   # 全件実行
python -m pytest -q -k "P-780 or C-514"               # ケースIDで絞り込み
python -m pytest -q --write-results=out/実施結果.xlsx  # J列を記入したExcel＋CSVを出力
python -m pytest -q test_xsd_cases.py --xsd-engine=validate   # XSDを validate() で判定
```

- オプションは必ず `--name=値` の形で指定してください（`--write-results 値` と空白で区切ると、
  pytest が値をテスト対象のパスと誤認して起動に失敗します）。
- Excel は `--cases-xlsx=PATH`、環境変数 `MAIML_CASES_XLSX`、このフォルダ直下の既定名、
  このフォルダ直下にある唯一の `.xlsx` の順に探します（macOS 由来の NFD のファイル名にも対応）。

## 既知の不具合（xfail）

`_known_issues.py` に、PyMaiML の既知の不具合（GitHub Issue の項目と対応）に当たる
ケースを載せます（2.0.0 時点では該当なし。対応済みの一覧はファイル内に記録）。これらには `xfail(strict=True)` を付けるので、

- 不具合が残っている間は `xfailed` となり、`pytest tests` は成功します（CIを止めない）。
- 不具合が直ってテストが通ると `XPASS(strict)` で失敗します。そのときは該当ケースを
  `_known_issues.py` から削除してください。
- `--no-known-issues` を付けると印を付けずに実行し、本来の判定を確認できます。
- Excel の実施結果（J列）には、印の有無にかかわらず実際の判定を記入します。

## ファイル構成

| ファイル | 役割 |
|---|---|
| `_cases.py` | Excel の3シートを読み、`Case`（ID・断片・期待結果・分類など）に変換 |
| `_known_issues.py` | 既知の不具合と該当ケース（xfail の対象） |
| `_harness.py` | XSD判定、MaiML文書への断片埋め込み、XML／Domain の比較 |
| `test_xsd_cases.py` | XSDケース |
| `test_sdk_cases.py` | SDKケース（分類とG列の確認内容に応じて確認を切り替え） |
| `conftest.py` | ケースの展開、オプション、実施結果の記録と出力 |

## 判定方法の詳細

### XSDケース
- 既定（`frame`）：実施要領の外枠 `<test xmlns=… xmlns:ex="urn:maiml-test" … id="target">` に断片を挿入し、
  PyMaiML 同梱の `maiml-property.xsd` を include したテスト用スキーマで検証します。
- lxml（libxml2）は XSD 1.0 の ID/IDREF 制約（未解決の IDREF、`idType` の値による ID 重複）を判定しないため、
  実施要領の指示どおり ID/IDREF の対応表で補完しています（`_idref_findings`）。
- `--xsd-engine=validate`：断片を MaiML 文書に埋め込み、`pymaiml.validation.validate()` の結果で判定します。

### SDKケース
- 断片は最小の妥当な `maimlRootType` 文書の `data/results/material` に**文字列のまま**挿入します
  （エスケープ・CDATA・コメント・空白をExcelの記載どおりに渡すため）。
  `id="target"` の参照先は `materialTemplate` の id として用意しています。
  XML全体検証シートの入れ子ケースは、ルートに `features="nested-attributes"` を付けます。
- 往復の共通確認：①出力が整形式 ②元の断片と出力の「xsi:type・key・属性・value・子要素」が一致
  （value は型に応じて意味で比較：float の INF/NaN/-0、decimal、dateTime、base64 のバイト列など。
  EncryptedData は接頭辞の違いを無視）③1回目と2回目の Domain が一致。
- G列の確認内容に応じた個別確認：字句保持、特殊値、nil／空文字／value省略の区別、
  bool の型付き読み込み、units・scaleFactor の編集、QName の名前空間解決、base64 をバイト列で保持、など。
- `SDK往復（pretty=True/False）` は両方の pretty 設定で確認します。

### 実施結果の記入規則
テストが成功したら期待結果と同じ値、失敗したら逆の値を J列に記入します。
XSDケースは「妥当＝OK／拒否＝NG」、SDK異常系は「拒否＝NG」なので、実際の判定と一致します。
