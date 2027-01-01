# コレクション、文字列、テキストファイル

## 単語を数える

リポジトリ直下で、新しい出力パスを指定して実行します。

```sh
python3 unifer.py --allow-read examples/words.txt --allow-write counts.txt examples/wordcount.uf
```

[入力](../examples/words.txt)を小文字にそろえ、改行、タブ、半角スペースで分割します。[プログラム](../examples/wordcount.uf)は Map に出現回数を記録し、Set の挿入順で次の内容を表示・保存します。末尾に改行は付きません。

```text
red: 2
blue: 2
猫: 2
```

## 入力と変換

```unifer
int score(String text) =
    text.toIntOrNone()
        .filter(n => 0 <= n <= 100)
        .map(n => n * 2)
        .orElse(0);
```

`score("45")` は 90、`score("101")` と `score("abc")` は 0 です。

- `print(value)` は改行なしで出力し、`println(value)` は改行を付けます。両者と標準入力の操作は Console エフェクトを持ちます。
- `readLine()` は末尾の改行を除いて `Some(text)` を返します。空行は `Some("")`、入力終了は `None` です。`readInt()` は1行を読み、整数にできない場合と入力終了時に `None` を返します。両者を区別する場合は先に `readLine()` を使います。
- `toIntOrNone(text)` は前後の空白を取り除き、符号付きまたは符号なしの10進整数を読みます。`toRatOrNone(text)` は整数、小数、分数（例 `"-3/4"`）を正確に読み取ります。どちらも ASCII 数字を使い、変換失敗や分母 0 は `None` です。文字列のメソッドとしても使えます。
- `toString(value)` は表示用の文字列を返します。数値や配列などでは `value.toString()` も使えます。

## Option と Result

| 操作 | Option | Result |
| --- | --- | --- |
| `map(f)` | Some の値を変換 | Ok の値を変換 |
| `flatMap(f)` | f が返す Option をそのまま返す | Ok の場合に f を実行。組み込みの失敗型は和を取り、それ以外のエラー型は共通 |
| `filter(p)` | 条件を満たさない場合は None | `filter(p, error)` で条件を満たさない場合は Err(error) |
| `mapError(f)` | 対象外 | Err の値を変換 |
| 状態の判定 | `isSome()`、`isNone()` | `isOk()`、`isErr()` |
| `orElse(value)` | None なら代替値 | Err なら代替値 |

対象のケースでだけコールバックを1回呼びます。コールバックのエフェクトは呼び出し元にも伝播します。代替値やエラー値を渡す引数は通常の引数と同様に先に評価します。

## 配列の組み合わせと切り出し

| 操作 | 結果 |
| --- | --- |
| `xs.zip(ys)` | 短い方の長さまで対応する要素をペアにする |
| `pairs.unzip()` | ペアの配列から2本の配列を作り、タプルで返す |
| `xs.chunked(n)` | n 個ずつ分割。末尾に余った要素も残す |
| `xs.windowed(n, step)` | 長さ n の完全な区間だけを step 個ずつずらして取得。step の既定値は 1 |
| `xs.get(i)` | 負の添字にも対応。範囲外なら None |
| `xs.first()`、`xs.last()` | 先頭、末尾を Option で取得。空なら None |

n と step は正の整数で、それ以外では DomainError になります。`[1,2,3,4].windowed(3)` は `[[1,2,3], [2,3,4]]` です。

## 数学

`gcd(a,b)`、`lcm(a,b)` は非負の最大公約数、最小公倍数を返します。`gcd(0,0)` と 0 を含む lcm は 0 です。`factorial(n)` は 0 で 1、負数で DomainError になります。`floor`、`ceil`、`round` は整数を返し、round のちょうど中間の値は偶数側に丸めます。

`average(xs)` と `xs.average()` は空なら None、整数と有理数の配列なら `Option<rat>` を返します。近似値の配列は格納済みの値を分数に変換して平均を求め、最後に元の近似型へ丸めます。

## ゲーム用乱数

```unifer
auto rng = new Random(42);
auto (roll, next) = rng.nextInt(1, 6);
auto (deck, after) = next.shuffle([1, 2, 3, 4, 5]);
auto (card, _) = after.choice(deck);
```

シードの下位64ビットから SplitMix64 の列を作ります。同じ生成器を同じ引数で使うと同じ結果になります。連続して引くときは戻り値の2番目にある生成器を渡します。ゲームや再現可能なシミュレーション向けです。

- `nextInt(low, high)` は両端を含み、low が high より大きい場合は DomainError です。
- `choice(xs)` は1要素を Option で返し、空なら None です。`shuffle(xs)` は元の配列を保って並べ替えます。
- `Random.nextInt(1, 6)`、`Random.choice(xs)`、`Random.shuffle(xs)` は生成器を返さず、Random エフェクトを持ちます。

## JSON

```unifer
auto data = new Map([("title", "Unifer")]);
auto text = toJson(data);
auto doc = text.flatMap(s => parseJson(s));
auto title = doc.map(j => j.get("title").flatMap(v => v.asString()));
```

ここで title は `Ok(Some("Unifer"))` です。`parseJson` は `Result<Json, String>`、`toJson` は `Result<String, String>` を返します。

- `get(key)` と `at(i)` は `Option<Json>` を返します。存在しないキーや範囲外は None、JSON の null は `Some` で受け取り `isNull()` で確認します。
- `asString()`、`asBool()`、`asInt()`、`asRat()`、`asArray()` は型が合えば Some、合わなければ None を返します。asInt は整数表記、asRat は整数・小数に使えます。小数の指数の絶対値が 10,000 を超える場合、asRat は None を返します。
- 不正な JSON、重複キー、NaN、Infinity は `Err("InvalidJson")` です。数値を読むときに浮動小数点を経由しません。
- 出力対象は Json、文字列、真偽値、数値、配列、文字列キーの Map です。有限小数で表せない有理数は `Err("NonTerminatingDecimal")`、対応しないキーや型は Err になります。任意のクラスからフィールドを自動抽出する機能はありません。

## 遅延列と並列操作

配列と Range の lazy() は有限の遅延列を返します。配列の parallelMap と parallelFilter は入力順を維持します。[遅延列、メモ化、並列処理](lazy.md)に使い方と制約をまとめています。

## 配列の基本操作

```unifer
auto cells = [0, -1, -1, 1];
auto flips = [1, 2];
auto targets = flips.append(0);
auto next = cells.updatedAll(targets, 1);
```

`next` は `[1, 1, 1, 1]` です。元の `cells` と `flips` はそのまま使えます。

| 操作 | 戻り値と境界での動作 |
| --- | --- |
| `length()`、`size()`、`isEmpty()` | 最初の2つは同じ要素数。最後は空なら true |
| `indices()` | 0 から要素数未満の添字を順に並べた配列 |
| `contains(x)`、`indexOf(x)` | `==` で検索。存在するかどうか、または先頭からの最初の位置。見つからないときは false、−1 |
| `prepend(x)`、`append(x)`、`concat(ys)` | 先頭に1要素を追加、末尾に1要素を追加、末尾に配列を連結 |
| `reversed()` | 逆順の配列 |
| `take(n)`、`drop(n)` | 先頭 n 個を取得、または除外。n は 0 から要素数の範囲に収める |
| `slice(start, end)` | start 以上 end 未満を取得。負の位置は末尾から数え、範囲外は端に収める。開始位置が終了位置以降なら空 |
| `updated(i, x)`、`updatedAll(indices, x)` | 指定した1か所、または全箇所を同じ値に置き換えた配列 |

更新の添字は通常の添字アクセスと同様に `-1` が末尾です。1つでも範囲外なら `IndexOutOfBounds` となり、途中の結果は返りません。重複指定は1回の指定と同じで、空の添字列なら内容は変わりません。長さ n の配列で k か所を更新するとき、`updatedAll` は配列を1回コピーし、指定された位置を順に書き換えるため、計算量は O(n + k) です。

`indices`、`reversed`、`updated`、`updatedAll` は既知の長さを保ちます。`prepend`、`append`、`concat` も長さが分かる入力から結果の長さを計算します。空の配列から始めるときは `Array<int> xs = [];` のように要素型を指定してください。

## 並べ替え、重複除去、集計

```unifer
auto scores = [80, 95, 80, 70, 99, 95];
auto leaders = scores.unique().sortedDescending().take(3);
auto words = ["red", "blue", "cat", "sky"];
auto groups = words.groupBy(word => word.length());
auto shortWords = groups.get(3).orElse([]);
```

`leaders` は `[99, 95, 80]`、`shortWords` は `["red", "cat", "sky"]` です。配列は変更されません。

| 操作 | 結果 |
| --- | --- |
| `sorted()`、`sortedDescending()` | 数値または文字列の昇順、降順 |
| `sortedBy(f)`、`sortedByDescending(f)` | f が返す数値または文字列を基準にした安定ソート |
| `unique()`、`uniqueBy(f)` | 要素またはキーが等しいもののうち最初の要素だけを残した配列 |
| `groupBy(f)` | キーごとの配列を持つ `Map<K, Array<T>>` |
| `countBy(f)`、`frequencies()` | キーまたは要素ごとの出現回数を持つ Map |
| `sum()`、`product()` | 数値の合計または積。空ならそれぞれ 0、1 |
| `sumOf(f)` | f が返す数値の合計。空なら 0 |
| `minOrNone()`、`maxOrNone()` | 数値または文字列の最小値、最大値を Some に包んだ値。空なら None |

キー関数は先頭から要素ごとに1回評価します。同じキーの要素は降順でも元の順序を保ちます。文字列は Unicode コードポイント順です。グループと出現回数の Map はキーの初出順で、グループ内の要素も入力順です。集計は左から行い、空の配列でも有理数や近似値の型を保持します。

## 整数範囲

```unifer
Range odds = (1..10).step(2);
auto lastFirst = odds.reversed().toArray();
auto total = odds.sum();
```

`lastFirst` は `[9, 7, 5, 3, 1]`、`total` は 25 です。`a..b` は両端を含み、a が b より大きいときは空です。`step(n)` は先頭から n 要素ごとに選び、0 以下なら DomainError になります。`reversed()` は現在の範囲を逆順にします。

`length()` と `size()` は要素数、`isEmpty()` は空判定、`contains(x)` と `x in odds` は所属判定に使います。`sum()` は等差数列の公式を使うので、どの操作も列全体を展開せず計算できます。`toArray()` は全要素を確保し、要素数が 4,294,967,295 を超えると Overflow になります。実際に確保できる長さは利用可能なメモリに依存します。

## 値としての Map と Set

```unifer
Map<String, int> initial = new();
auto counts = initial.put("red", 2);
auto more = counts.put("red", counts.get("red").orElse(0) + 1);
auto colors = new Set(["red", "blue", "red"]);
```

initial は空のまま、counts の red は 2、more では 3 です。更新操作は新しい値を返します。空の値は `new Map<String, int>()` や `new Set<int>()` と書くこともできます。要素型が分かる配列からは `new Map([("a", 1), ("b", 2)])` のように型を推論します。

| 型 | 操作 | 意味 |
|---|---|---|
| 共通 | size(), isEmpty(), contains(k), remove(k) | 件数、空判定、存在判定、除去。存在しないキーの除去は元の値を返す |
| Map | put(k, v), get(k) | 追加または置換。取得結果は Option で、見つからなければ None |
| Map | keys(), values(), entries() | キー、値、または (キー, 値) の配列 |
| Set | add(x), toArray() | 要素の追加と配列への変換 |
| Set | union(s), intersection(s), difference(s) | 和集合、共通部分、左側にだけ含まれる要素 |

`in` と `foreach` の対象は Map のキーまたは Set の要素です。列挙は最初に追加した順です。同じキーへの put は位置を変えず最後の値を採用します。和集合は左辺の後ろに右辺の新規要素を並べます。等価性は列挙順に依存しません。キー照合には Unifer の構造的等価性を使います。削除したキーを再度追加すると、末尾に移動します。

内部ではハッシュ値と挿入順を別々の基数木で管理します。通常の更新では変更した経路だけをコピーし、他の部分は更新前の値と共有します。[所有権解析](ir.md#コレクションの更新)で再利用が可能なときは、更新先が専有する節点だけを書き換えます。ハッシュ値が衝突した場合は同じバケット内で各キーを `==` で比較します。たとえば `1` と `1r` は同じキーで、`true` と `1` は別のキーです。配列や入れ子のコレクションはハッシュ計算に要素数に応じた時間がかかります。同じハッシュ値にキーが集中すると、そのバケット内の探索時間は件数に比例します。

## String

| 操作 | 結果 |
|---|---|
| length(), isEmpty(), chars() | Unicode コードポイント数、空判定、各コードポイントの文字列配列 |
| trim(), lower(), upper() | 両端の空白除去、小文字化、大文字化 |
| contains(s), startsWith(s), endsWith(s) | 部分一致、前方一致、後方一致 |
| indexOf(s), replace(old, next) | 最初の位置（存在しない場合は -1）、すべての一致を置換 |
| padStart(n, fill), padEnd(n, fill) | 全体が n 文字になるまで左右いずれかを fill の繰り返しで埋める。既に長ければそのまま |
| repeat(n) | 文字列の n 回の繰り返し |
| replaceFirst(old, next), replaceRange(i, j, next) | 最初の一致または半開区間 [i, j) を置換。範囲は substring と同じ |
| matches(pattern), findAll(pattern) | 正規表現による全体一致判定、または重ならない一致全体の配列 |
| replaceRegex(pattern, next) | 一致した各部分を next で置換。置換文字列はそのまま使用 |
| substring(start, end) | 先頭を 0 とする半開区間。0 ≤ start ≤ end ≤ length() を満たさない場合は IndexOutOfBounds |
| lines(), split(sep) | 行末を除いた行配列、指定文字列での分割。空区切りは chars() と同じ |
| Array&lt;String&gt;.join(sep) | 区切りを挟んで連結 |

`" a,b ".trim().split(",").join("/")` は `"a/b"` です。結合文字を含む見た目の一文字は複数のコードポイントになる場合があります。substring の失敗は try で扱えます。

`"42".padStart(5, "0")` は `"00042"` を返します。負数、空の埋め文字、4,194,304 コードポイントを超える指定幅や繰り返し結果は DomainError になります。

正規表現は Python の re 構文を使い、不正な式は FormatError になります。キャプチャの有無で findAll の戻り値の形は変わりません。実行時専用で、const と Web 変換では使用できません。パターンによっては照合時間が急増するため、信頼できるパターンを使ってください。

[日時・Path・データ構造・統計・テスト](toolkit.md)も参照してください。

## 読み書きの許可と失敗

- `readText(String name)` は `Result<String, String>` を返し、FileRead 効果を持ちます。UTF-8 の先頭の BOM は取り除き、改行を保持します。
- `writeText(String name, String text)` は `Result<int, String>` を返し、FileWrite 効果を持ちます。新しいファイルだけを作成し、成功時は BOM なし UTF-8 のバイト数を返します。途中の書き込み失敗では不完全なファイルが残ることがあります。
- いずれも既定では許可されません。CLI で --allow-read と --allow-write を必要なパスごとに指定します。ソース内では末尾のファイル名だけを使います。読み書きは別の許可で、同じ操作への同名ファイルの重複指定はできません。REPL には許可を渡せません。
- 1 回の上限は 4 MiB です。失敗は Err に PermissionDenied、FileNotFound、AlreadyExists、InvalidUtf8、TooLarge、IOError のいずれかを格納します。既存の出力を残したまま再実行すると AlreadyExists になります。
- --check と --effects はファイル関数を実行しません。ファイル関数は直接呼び出してください。高階関数に渡すときはラムダで包みます。これらの許可はテキスト API だけを対象とし、ソースの import や CLI 自身の入力とは独立しています。
