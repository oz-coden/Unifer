# 名前空間とパッケージ管理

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
| [std:structures](../stdlib/structures.uf) | Queue, Stack, Deque, PriorityQueue | 取り出した値と残りの構造をペアで返します。 |
| [std:linear](../stdlib/linear.uf) | Vector, Matrix, Complex | rat を成分に持つベクトル、行列、複素数です。 |
| [std:stats](../stdlib/stats.uf) | median, variance, stddev | 中央値、母分散、母標準偏差を求めます。空配列なら None です。 |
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

通常の実行はロックを要求しません。変更内容を確認した後で pkg lock を実行し、マニフェストとロックを一緒にバージョン管理してください。Unifer のローカル依存はダウンロードしません。

## npm 依存の管理

同じプロジェクトで複数の npm パッケージを組み合わせられます。型検査と補完には Python だけで十分です。パッケージの追加・復元には npm と Node.js が必要です。以下の [サンプル](../examples/npm/managed/main.uf) は Node.js 24 で検証しています。

```sh
python3 unifer.py --check examples/npm/managed
python3 unifer.py pkg --project examples/npm/managed install
python3 unifer.py pkg --project examples/npm/managed verify
python3 unifer.py --locked --run-js examples/npm/managed
```

サンプルが出力する最後の行は `['hello-unifer', 'type-script']` です。余白や大文字小文字の異なるラベルを揃えて、空文字と重複を取り除きます。

### 新しいプロジェクト

```sh
python3 unifer.py pkg --project tags init Tags
python3 unifer.py pkg --project tags add npm:lodash
python3 unifer.py pkg --project tags add npm:validator
python3 unifer.py pkg --project tags add npm:change-case@5.4.4 --exports camelCase kebabCase split
python3 unifer.py pkg --project tags tree
```

tags/main.uf をサンプルと同じ内容に書き換えたら、次のコマンドで依存関係を固定して実行します。

```sh
python3 unifer.py pkg --project tags lock
python3 unifer.py --locked --run-js tags
```

- 現在のディレクトリがプロジェクトのルートなら `pkg add`、`pkg remove`、`pkg install` は `add`、`remove`、`install` と省略できます。別のディレクトリを指定するときは `pkg --project DIR` を使います。
- Lodash と validator はバージョンと公開関数を固定しています。生成した TypeScript を検査できるように、対応する @types も取得します。
- 他の npm パッケージには完全なバージョンと関数名のリストを指定します。宣言ファイルは配布物内の types、typings、index.d.ts の順で指定先を決めます。必要に応じて `--types dist/index.d.ts` でパッケージ内のパスを指定します。宣言の変換には固定した TypeScript を一時的に使用します。必須引数と戻り値が String、bool、`Array<String>` の関数と、一部の総称配列関数に対応します。必須フィールド2〜8個のレコード、String または bool の引数を1個受け取って同じ範囲の型を返す同期コールバック、直接 await する Promise 戻り値も使えます。
- 登録済みのパッケージを変更する場合は `pkg --project tags remove npm:change-case` で登録を解除し、必要な版と公開関数を指定して追加します。変更後はプログラムを検査してから再度 lock を実行します。追加・削除時には残りの依存も解決し直すため、ロックの差分を確認してください。

### 保存と復元

`unifer.json` の npm に直接依存の版と追加関数の型情報を保存します。この欄があると、組み込みパッケージも含めて未登録の npm インポートを拒否します。追加先はプロジェクトのルートのみで、ローカル依存先による個別の npm 登録や `--npm-bindings` との併用には対応していません。npm 欄のない従来のプロジェクトは引き続き従来の規則で動作します。

`unifer.lock.json` には npm のロック情報も入ります。両方の JSON をバージョン管理に含めてください。別の環境では `pkg install` がロックを使って npm ci を実行します。npm のロック形式は v3、配布元は registry.npmjs.org、整合性情報は SHA-512 に対応します。JSON は各 256 KiB 以下、直接登録する npm パッケージは最大 64 件です。verify は依存情報と直接依存のインストール済みバージョンを照合します。展開済みの全ファイルの改変検査は行いません。

`.unifer/npm` は再生成される専用ディレクトリです。手書きのファイルを置かないでください。プロジェクト直下の package.json、package-lock.json、node_modules は変更しません。依存の取得には `--ignore-scripts` を指定し、エディタや型検査からはインストールしません。`--run-js` は Node.js の権限でパッケージを実行します。信頼するプロジェクトと依存に限って使用してください。

JS・TS 出力には npm の import が残ります。出力先からパッケージを解決できる場所で実行してください。オフライン HTML は引き続き Lodash と validator のみに対応します。
