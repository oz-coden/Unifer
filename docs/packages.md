# 名前空間とローカルパッケージ

## サンプルを実行する

Python 3.10 以上を使います。リポジトリ直下で次のコマンドを実行します。ネットワーク接続や外部パッケージは不要です。

```sh
python3 unifer.py pkg --project examples/shop tree
python3 unifer.py pkg --project examples/shop verify
python3 unifer.py --locked examples/shop
```

[shop](../examples/shop/main.uf) は retail と wholesale の両方が公開する price を呼び出します。最初の行に `[12, 8]`、次に合計の `20`、重複を取り除いた `tea, coffee`、最後に tea の出現回数 `2` が表示されます。

```unifer
import "std:math" as math;
import "pkg:retail" as store;
import "pkg:wholesale" as bulk;

void main() {
    println(math::sum([store::price(10), bulk::price(10)]));
}
```

## モジュールの呼び出しと use

```unifer
import "std:math";
use math.{sum, square as sq};

void main() {
    auto xs = [1, 2, 3];
    println(math.sum(xs)); 6
    println(math::sum(xs)); 6
    println(sum(math, xs)); 6
    println(sum(xs)); 6
    println(xs.map(math.square)); [1, 4, 9]
    println(sq(4)); 16
}
```

標準モジュールの別名を省略した場合は末尾の名前を使えます。上の math は std::math を指します。別名を明示した場合はその別名または元の完全な名前空間を使います。

| 書き方 | 解決規則 |
|---|---|
| `math.sum(xs)` | math がモジュール名なら sum を呼び出します。同名の引数やローカル変数があれば値側のメンバー呼び出しを優先します。 |
| `math::sum(xs)` | 名前空間を明示します。同名のローカル変数があってもモジュールを参照します。型名やパターンにも :: を使えます。 |
| `sum(math, xs)` | 先頭の位置引数がモジュール名のとき、そのモジュールの sum に残りの引数を渡します。math が値なら通常の引数です。 |
| `use math.sum;` | そのファイルで sum を直接使えます。 |
| `use math.{sum, square as sq};` | 複数の名前を選択し、必要に応じて別名を付けます。 |
| `use math.*;` | 参照可能な宣言を一括で取り込みます。名前の衝突を避けるには、個別指定と as を使います。 |

use は import の後、最初の宣言より前に置きます。区切りには :: も使えます。別のファイルへの再公開はありません。複数の異なる定義を同じ名前で取り込むと、未使用でも検査に失敗します。関数内ではローカルの束縛が優先されます。

モジュールは名前解決の段階で決まります。実行時に引数が増えることはありません。モジュール自体を変数に保存したり、実行中に切り替えたりすることはできません。関数は `auto f = math.sum;` のように値として扱えます。どの表記でも元の関数の型、アクセス範囲、効果が適用されます。

## 名前の解決

ライブラリの先頭に名前空間を 1 個宣言できます。宣言は import より前に置きます。名前空間の区切りは空白を挟まない `::` です。値のメソッド呼び出しには従来どおりドットを使います。

```unifer
namespace retail;

private int fee(int n) = n + 2;
public int price(int n) = fee(n);
```

- 同じ名前空間の定義は短い名前で参照できます。関数の引数、先に宣言したローカル変数、ラムダ引数が優先されます。別の名前空間の定義を使うには、名前空間を直接 import して、修飾名または use で取り込んだ名前を使います。別名の有効範囲はそのファイル内です。
- `import "lib/tax.uf" as tax;` のように名前空間を宣言したローカルファイルにも別名を付けられます。別名は元の名前を隠しません。無名のファイルは従来の共有スコープを使います。
- クラス、型別名、列挙型、列挙子、定数、関数に対応します。トップレベルの演算子定義は無名のファイルに限ります。名前空間付きのクラスではメンバー演算子を使えます。main は無名の起点ファイルに置きます。
- 別のパッケージに見えるのは public とアクセス指定のない公開宣言です。internal は同じパッケージ内、トップレベルの private は同じファイル内、package は同じパッケージの同じディレクトリ内に限ります。依存先の起点ではパッケージ名と同じ名前空間を宣言し、その内部のファイルは同じ名前空間かその配下に置きます。
- import、use、namespace はファイルローダーで処理します。REPL では使用できません。循環 import、同じ完全修飾名の別ファイルでの定義、名前空間の異なるパッケージ間での共有はエラーです。

## 標準ライブラリ

Option・Result とその列挙子は自動的に利用できます。Array、Map、Set、String の組み込み操作も従来どおりです。次のモジュールは必要なものだけを import します。例えば `import "std:collections" as seq;` と書くと `seq::unique(xs)` と `std::collections::unique(xs)` のどちらでも呼べます。

| モジュール | 公開関数 | 振る舞い |
|---|---|---|
| [std:math](../stdlib/math.uf) | clamp, sum, product, square | int の演算。clamp は下限が上限を超えると事前条件違反になり、上下限が等しい場合はその値を返します。空配列の合計は 0、積は 1 です。 |
| [std:text](../stdlib/text.uf) | words, isBlank, frequencies | 行、半角スペース、タブで単語を分けます。頻度集計は大文字と小文字を区別します。 |
| [std:collections](../stdlib/collections.uf) | unique, flatten, first, compact | 順序を保つ重複除去、1 段の連結、Option での先頭取得、None を除いた中身の取り出しです。 |
| [std:io](../stdlib/io.uf) | readLines, writeLines | Result を返します。行末を除去して読み、LF 区切りで書きます。末尾に LF を追加しません。 |

IO の許可は [readText と writeText](values.md) と同じです。import だけで権限は増えません。readLines は FileRead、writeLines は FileWrite を呼び出し側に伝播します。

## 新しいプロジェクトを作る

```sh
python3 unifer.py pkg --project demo init demo
python3 unifer.py pkg --project demo/vendor/util init util --lib
python3 unifer.py pkg --project demo add vendor/util
```

demo/main.uf を次の内容に置き換えます。

```unifer
import "pkg:util";

void main() {
    println(util::identity(8));
}
```

```sh
python3 unifer.py pkg --project demo lock
python3 unifer.py --locked demo
```

--project の省略時は現在のディレクトリを使います。add に渡すパスはそのプロジェクトからの相対パスです。依存ライブラリはあらかじめプロジェクト内に配置します。init は既存のエントリーファイルの内容を保ち、既存のマニフェストは置き換えません。

| コマンド | 動作 |
|---|---|
| pkg init NAME [--lib] | unifer.json とアプリ用 main.uf またはライブラリ用 lib.uf を用意 |
| pkg add PATH | ローカルのマニフェストから名前と完全一致バージョンを取得し登録。同じパスで再実行するとバージョンを更新 |
| pkg remove NAME | マニフェストから依存を解除。ソースは残す |
| pkg tree | 各パッケージの名前、版、プロジェクト内のパス、直接の依存先を列挙 |
| pkg lock | 依存解決と検査に成功したら unifer.lock.json を生成・更新 |
| pkg verify | ロックとの一致を確認し、プログラムを検査。main は実行しない |
| --locked DIR | ロックとの一致を確認してから起点を実行。--check、--effects と併用可能 |

## バージョンと再現性

```json
{
  "name": "demo",
  "version": "0.1.0",
  "entry": "main.uf",
  "dependencies": {
    "util": {"path": "vendor/util", "version": "0.1.0"}
  }
}
```

名前は英字から始まる英数字とアンダースコアで、std は予約済みです。バージョンは 3 つの非負整数の完全一致です。各パスは宣言元を基準に解決します。プロジェクト外への参照、同名の複数パッケージ、循環依存、未登録の pkg: 参照は拒否します。パッケージは最大 128 個、深さは最大 32 です。ファイル数と容量には[モジュールの上限](modules.md)も適用されます。

ロックには全マニフェストの内容と、起点から実際に読み込む依存先の .uf および標準ライブラリの SHA-256 を記録します。UTF-8 の先頭 BOM と改行形式の違いは正規化されます。アプリ本体のソース、未使用の依存ファイル、インタプリタ本体はハッシュの対象外です。再現には同じバージョンのインタプリタと、依存ソースを含めたディレクトリ一式が必要です。

通常の実行はロックを要求しません。変更内容を確認した後で pkg lock を実行し、マニフェストとロックを一緒にバージョン管理してください。外部レジストリ、リモート取得、バージョン範囲の解決、インストール時スクリプトは未対応です。
