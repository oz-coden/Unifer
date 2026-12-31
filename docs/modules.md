# ファイル分割と配列の検索

[実行例](../examples/party/main.uf) は Player 型とパーティーの判定処理を別ファイルに置いています。リポジトリ直下で次のコマンドを実行します。

```sh
python3 unifer.py --check examples/party/main.uf
python3 unifer.py --effects examples/party/main.uf
python3 unifer.py examples/party/main.uf
```

実行結果は順に 2、false、true、Mage です。HP が 50 未満のメンバーは 2 人で、最初に見つかるのは Mage です。

## 読み込み規則

```unifer
import "lib/player.uf";
import "lib/party.uf";
```

ファイル先頭に 1 行 1 件ずつ書きます。空行とコメント行を挟めます。パスは各ファイルからの相対指定で、同じディレクトリかその配下の .uf を指します。区切りは / です。絶対パス、親への移動、外部に出るシンボリックリンクは使えません。ファイルローダーが構文解析の前に処理するため、REPL では使えません。

依存先を先に読み、同一の解決済みパスは一度だけ処理します。循環はエラーです。試作版の上限は深さ 64、合計 256 ファイル、合計 4,194,304 文字です。

起点と推移的な依存先を合わせて検査します。名前空間の指定を省略したファイルでは、別ファイル同士の同名宣言は非公開でも衝突します。同名の宣言を区別するには [名前空間と別名](packages.md) を使います。main を宣言できるのは起点だけです。単体でも検査できるよう、各ファイルが使う定義を直接 import することを推奨します。

| トップレベルの指定 | 参照できる範囲 |
|---|---|
| private | 宣言と同じファイル |
| package | 宣言と同じディレクトリ |
| internal | 同一パッケージ内 |
| public または省略 | 名前空間を import した他のパッケージからも参照可能 |

## 配列操作

```unifer
auto xs = [[1, 2], [3, 4]].flatMap(row => row);
auto first = xs.find(x => x > 2);
auto value = match (first) {
    Some(x) => x,
    None => 0
};
```

flatMap は各コールバックが返す配列を順に 1 段だけ連結します。find は最初の一致を Option に包みます。any、all、find は結果が決まった時点で探索を終えます。count は条件を満たす要素を最後まで数えます。これらの判定には bool が必要です。空配列では順に any は false、all は true、find は None、count は 0 です。コールバックが持つ効果は呼び出し側の解析にも使われます。

## 分割と累積計算

[配列操作の例](../examples/sequence.uf) では、増減量から合計の推移を計算します。

```unifer
auto changes = [4, 3, -2, 6];
auto (gains, losses) = changes.partition(x => x > 0);
auto history = changes.scan(0, (total, x) => total + x);
```

partition は各要素を順に一度ずつ判定し、`([4, 3, 6], [-2])` を返します。scan は初期値も含めて `[0, 4, 7, 5, 11]` を返します。空配列の scan は初期値だけを含みます。

`history.takeWhile(x => x < 6)` は `[0, 4]`、`history.dropWhile(x => x < 6)` は `[7, 5, 11]` です。両方とも 7 で判定を打ち切るので、後続の 5 は後半に残ります。

`history.mapIndexed((i, x) => (i, x))` は各要素に 0 始まりの整数添字を付けます。いずれも配列を第 1 引数にした関数記法で呼べます。
