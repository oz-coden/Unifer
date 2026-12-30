# 構築・効果・列挙型

仕様草案。コンストラクタの部分適用は暫定表記です。

## new と部分適用

```text
auto a = new Player(100);
Player b = new(100);
auto makePlayer = new Player(_);
auto c = makePlayer(100);
```

最初の2行は同じ生成操作を指定します。2行目では期待型からクラスを解決します。3行目は `(int hp) => new Player(hp)` と同じ関数値です。コンストラクタが複数ある場合は、候補を一意に決めるために期待する関数型が必要になることがあります。

通常のメソッドに対する `p.damage(10)` と `damage(p, 10)` の変換は、すでに存在する値 p を第1引数に渡します。生成前のインスタンスに対する呼び出しではこの変換を使えません。new は生成を指定する構文なので、`Player(new, 100)` のように引数へ渡すことはできません。

部分適用で固定した引数は関数を作る時点で評価します。インスタンスの生成、初期化と不変条件の検査は呼び出すたびに行い、その失敗は呼び出し側に伝播します。型変換の int(x) や列挙型のケース構築には new を要求しません。

## where による効果の上限

```text
rat divide(int x, int y) where pure = x / y;
rat ratio(int x, int y) where effect Failure where y != 0 = x / y;
int identity(int x) where effect {} = x;
```

| 表記 | 許容する効果の上限 |
|---|---|
| 省略 | 実装から推論。抽象宣言では上限を指定しない |
| `where pure` | `where effect Failure` と同じ。SideEffect を許さない |
| `where effect DivisionByZero` | 指定した失敗とその派生だけ |
| `where effect {}` | 副作用も失敗も許さない |

効果の上限は関数ごとに一つだけ指定できます。複数の効果を許す場合は `where effect {FileRead, ConstraintViolation}` のように列挙します。条件の検査で起こり得る失敗も上限に含めます。

上限と推論結果は区別します。divide のゼロ除算は許容され、ratio は本体の評価前に条件違反で失敗できます。pure は無失敗や停止の保証を意味しません。効果はオーバーロードの選択に使いません。

## enum と match

```text
enum Direction { North, South, East, West }
enum Option<T> { Some(T value), None }
enum Result<T, E> { Ok(T value), Err(E error) }
```

Option と Result は標準ライブラリで宣言する型の例です。各 enum は閉じた基底型、各ケースはその派生型に相当します。型の外からケースは追加できません。内部のメモリ配置は規定しません。

引数のないケースは値として、データ付きケースは構築関数として使えます。match はケースと公開されたデータを分解します。ガードの付いた枝だけでは、そのケースのすべての値を処理したことにはなりません。ケースを追加すると既存の match の網羅性を再検査します。

[配送状態の例](../examples/delivery.uf)では、Pending は値、Sent と Failed は文字列を一つ受け取るケースです。同じ文字列を持っていてもケースが異なれば別の値になります。
