# 処理系の構成

## 実行経路

Unifer 0.50.0 では、型検査から得た情報を構文木評価器、命令列の実行器、コード生成器で共有する。通常の実行は Python だけで完結する。Web、C99、npm の各機能には個別の依存関係がある。

| 境界 | 担当 | 利用側の前提 |
|---|---|---|
| 宣言の解決 | frontend.py、modules.py、package_manifest.py | 構文木の準備とパッケージ記述の読み取りを分離する |
| 型・呼び出し | type_model.py、typecheck.py、standard_checks.py、intrinsics.py | 型の比較と、式に変換を記録する操作を区別する。標準関数の診断と補完が同じ定義を参照する |
| 解析結果 | frontend.AnalysisTables | ノードごとの変換、呼び出し先、型引数などの表を解析完了時に読み取り専用にする |
| 実行 | unifer.Machine、runtime_values.py、runtime_calls.py | 実行環境、値の等価性・表示、ホスト呼び出しを分担する |
| 型付き中間表現 | scalar_ir.py、lowering.py、class_ir.py、ir_conversions.py | 呼び出し、分岐、具体化したクラス、引数と戻り値の変換をレジスタ命令に落とす |
| 中間表現の型 | ir_types.py | 配列、タプル、クラスなどの型を読み書きし、構造と比較可能性を判定する |
| 検証 | ir_schema.py、typed_ops.py、ir_numeric.py、ir_library.py | 分岐先、値の定義、型、コールバック、標準操作の契約を検査する |
| 出力 | ir_ts.py、web_runtime.py、native_c.py、native_runtime.h | 対応していない機能は出力先の制限として報告する |
| ネイティブ実行 | native_runner.py | コンパイラと実行プログラムの起動、停止、一時ディレクトリの後始末を受け持つ |

### 解析結果の有効期間

同じ Machine で再度 run を呼び出すと、宣言、型情報、実行用の命令列を作り直す。以前の解析表を保持している利用側は引き続きその内容を参照できる。数値の精度やホストの設定は引き継ぐ。

解析表のキーには構文木ノードのプロセス内識別子を使う。検査した木と対応する表を同じ実行単位で扱う。別プロセスで並列実行する際は、元のソースのスナップショットから解析表を作り直す。実行中にディスク上のソースを読み直さない。言語サーバーは実行に入る前の解析を利用する。

### 変換と呼び出しの境界

たとえば整数配列の map に rat を受け取る関数を渡すと、呼び出し側から見える入力は int のままになる。変換用の小さな関数が、実引数を rat に昇格させてから元の関数を呼ぶ。入力型が一致する場合は元の関数を使う。型付きラムダでは引数とキャプチャ用のレジスタを確定してから変換命令を置く。同じ変換規則を、配列の要素、タプルのフィールド、条件分岐の各経路、foreach の変数にも使う。

戻り値の変換は式形式とブロック形式の両方で式に記録する。選ばれなかった条件分岐の式や副作用は実行しない。

### 中間表現の互換性

Python からは既定の `engine="ir"` で検査した Machine を使う。`engine="ast"` は変換に必要な命令列を作らない。

```python
from pathlib import Path
from unifer import Machine
import scalar_ir
import ir_ts
import native_c

vm = Machine.from_file(Path("examples/arrays.uf"))
vm.run(check_only=True)
ts = ir_ts.emit(scalar_ir.lower(vm, "web"), typed=True)
c = native_c.emit(scalar_ir.lower(vm, "native"))
```

共通の型付き命令を調べるときは scalar_ir.lower(vm) を使用する。Web 向けには非同期呼び出しの制約を追加で検査する。C99 では main から到達する関数を対象に、対応する命令と型を検査する。npm のレコード型はフィールド名を保持し、境界で JavaScript オブジェクトとの対応を検査する。

既存の scalar_ir.export(vm, web=True) と web_ops の公開名は引き続き利用できる。従来の無名タプルは tuple 命令で表す。名前を持つ場合は namedTuple 命令にラベル列を保持する。明示的な int 変換は文字列を読み取る intText と、小数部分をゼロ方向に切り捨てる truncateNumber に分かれる。これらの命令を含む出力には対応版の変換器が必要になる。独立配布可能な ir_c.py はスカラー形式専用で、埋め込み検証器と ir_schema.py の一致をテストする。

## 値の比較と表示

- 同じ位置にあるラベルもタプルの値の一部として比較する。片方だけが名前付きの場合や、名前の順が異なる場合は、値が同じでも等価にならない。型注釈だけを付けた無名タプルはリテラルと等価になる。
- 配列、タプル、クラス内の数値にも厳密比較を再帰適用する。たとえば [1] == [1r] は真で、[1] === [1r] は偽になる。空の配列同士や、フィールドのない同名クラスのインスタンス同士は、型引数の違いだけでは区別しない。代入時の型制約は別途検査する。
- 近似型の負のゼロは表示時に正のゼロと同じ表記を使う。整数と有理数の十進入出力は Python プロセス全体の桁数設定を変更しない。大きな値には相応の計算時間とメモリが必要になる。
- 配列やコレクション内の文字列では、表示されない Unicode 文字をエスケープする。C コードには生成に使った Python の文字分類に基づく範囲表を含める。

## 変更時の確認

```sh
python3 -B tests/check_grammar.py
python3 -B -m unittest discover -s tests
```

tests/test_architecture.py は関数内の import を含む依存グラフから循環を検出する。型検査専用の import は除外する。tests/test_consistency.py は複数の実行方式から同一の期待値と照合する。Node.js、C99 コンパイラ、GMP がない場合は該当する実行検査が省略される。プロセス停止の検査には POSIX シグナルを使用する。
