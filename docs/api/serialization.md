# pymaiml.serialization

::: pymaiml.serialization

## 値の保持

- StringTypeの文字データは型変換や空白削除をせずに保持します。
  XMLコメントと処理命令自体は文字データではありませんが、直後の文字データは
  欠落させません。コメントに見える文字列を値として保持する場合はXMLで
  エスケープするかCDATAを使用してください。
- pretty=True/Falseの違いによって各単純内容の文字列値は変化しません。
  XML仕様の改行正規化は適用されます。
- float/doubleはMaiML-Domain上では従来どおりPythonの数値です。
  読み込んだ元のproperty/contentオブジェクトが存続し、値（リストの場合は
  全数値）が変わっていない場合は、読み込み時の字句表現をSDK内の弱参照
  メタデータから再利用します。コピー、新規構築、値が変わったオブジェクト
  （リストの場合はリスト全体）には現在の値から生成した表記を使用します。
  この機能はXML全体の完全往復や数値型が持たない精度の保持を保証するものでは
  ありません。

## 読み込み前の検証

- `load()`/`loads()`は既定（`validate=True`）で最初に`pymaiml.validation`の検証を
  実行し、エラーがあれば`MaimlValidationError`を送出します。警告・参考情報では
  止めません。検証結果は`LoadedMaiml.validation`で確認できます。
- 妥当かどうかの判定は`pymaiml.validation`だけが行います。`validate=False`で
  検証を省いた場合、妥当でない入力に対する動作は保証しません。

## nil・コメント・scaleFactor・dateTime

- `<value xsi:nil="true"/>`は値なし（`None`／空リスト）として読み込み、値を
  設定しないまま出力すると`xsi:nil="true"`を書き戻します（value省略とは区別）。
- `<value>`内のコメント・処理命令は、値が未編集であればそのまま書き戻します。
- `scaleFactor`属性とdateTimeの字句（`1e-9`、`Z`、7桁以上の小数秒、`24:00:00`
  など）は、float/doubleの値と同じ方法で、未編集なら元の字句を書き戻します。
