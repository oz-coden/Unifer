# 判定例

処理系の実装時に使用する期待結果です。各行は独立した式または宣言で、式の結果はテスト側が受け取ります。

| ID | 入力・条件 | 期待結果 |
|---|---|---|
| N1 | `2 ** 3` | rat の 8 |
| N1 | `0 ** -1` | DivisionByZero |
| N2 | i8 の 100 同士を足して int に代入 | 代入前に Overflow |
| N3 | i8 の −128 と −1 で // と % を別々に評価 | 商は Overflow、余りは 0 |
| N4 | `0.1 + 0.2 === 0.3` | true |
| N5 | `0.5f64 == 0.5` と `0.5f64 === 0.5` | true と false |
| E1 | where {Failure} を指定した関数内で Console を伴う関数を受け取り実行 | 呼び出しを拒否 |
| E3 | `try (1 / 0)` | DivisionByZero を保持する Err |
| V1 | 偶数制約のある子で親の with による奇数への更新 | InvariantViolation が許可されていれば失敗。失敗禁止なら安全性を証明できない実装を拒否 |
| V2 | [player.uf](../examples/player.uf) | 100、70 の順。最適化で旧値を壊さない |
| F3 | `add(readNumber(), _)` で作った関数を2回実行 | readNumber は生成時の1回だけ |
| S3 | 戻り値が Player の `p.damage(10);` | 暗黙の破棄を拒否 |
| L3 | [tasks.uf](../examples/tasks.uf) で Network が未提供 | try の有無にかかわらず実行前に診断 |
| P2 | fetchText で生成したタスクを開始しない | ホスト呼び出しは 0 回 |
| P2 | 同じタスクを複数回 await | ホスト呼び出しは 1 回 |
| P2 | tasks.uf に空の応答表を提供 | started、unavailable の順に出力。main の効果は Console、Network |

## where の境界例

[制約の仕様草案](../docs/where.md)と[サンプル](../examples/constraints.uf)に対応します。

| 入力・条件 | 期待結果 |
|---|---|
| Gauge の初期値 hp = 10、maxHp = 100 | 成功 |
| 上の値を resize(5) で更新 | InvariantViolation。変更前の値は有効 |
| 同時に hp = 150、maxHp = 200 に更新 | 成功。途中の状態では検査しない |
| doubleScore(4)（[関数の入口と出口](../docs/where.md)） | 引数 result は 4、戻り値は 8 |
| try doubleScore(-1) | result の事前条件が本体の実行前に失敗し Err |
| void 関数に `where return >= 0` | 戻り値がないためコンパイル時に拒否 |
| `where x > 0 && return > x` または `where 0 < x < return` | 入口と出口の分離を求めるコンパイルエラー |
| `where low <= return <= high` | 両比較とも事後条件として許可 |
| ratio(0)（先行条件の例） | 除算の前に PreconditionViolation |
| ratio の事前条件を逆順にする | 除算の失敗を排除できずコンパイルエラー |
| override に新しい事前条件を追加 | コンパイルエラー |
| override で事後条件を追加 | 親、子の順で検査し、親の効果上限を守る |
| clamp(15, 0, 10) | 10 |
| clamp(5, 3, 3) | 3 |
| Comparable<T> を満たさない型で clamp を呼ぶ | 型制約違反 |
| where {} と where {Failure} を併記 | 効果上限の重複で拒否 |
| try clamp(5, 10, 0) | 本体実行前に失敗し Err |
| clamp の本体だけを x に変え、clamp(15, 0, 10) | 出口で PostconditionViolation |
| try NonZeroInt(0) | Err。除算は実行されない |
| reciprocal(NonZeroInt(4)) | 正確な 1/4 |
| int n = 0 where n; | bool 以外の条件を拒否 |
| 条件式で Console を使用 | コンパイル時に拒否 |

## 初期化と制約の位置

[Meter の例](../docs/where.md)で、フィールドの where を使う版と、同じ条件をクラス本体の独立した where に移した版の両方を検査します。

| 入力・条件 | 期待結果 |
|---|---|
| new Meter(100) | 両方成功。コンストラクタによる maxHp の設定を待って検査 |
| try new Meter(50) | 両方とも InvariantViolation を保持する Err |
| 通常のローカル宣言 int hp = 100 where hp <= 50; | ConstraintViolation。hp は利用可能にならない |
| int x = 1; の後に独立した where x > 0; | 条件が真でもコンパイル時に拒否 |
| int x = 1; に続けて int y = x where y > 0; | 成功。x と y はともに 1 |

## 構築・効果・列挙型

| 入力・条件 | 期待結果 |
|---|---|
| new Player(_) を取得 | 取得時には Player の初期化を実行しない |
| Player(new, 100) | new を値として使えないため拒否 |
| where {Failure} の関数に Console を追加 | 外部効果のため拒否 |
| [配送状態](../examples/delivery.uf)の describe | pending、UF-42 の順に出力 |
| describe から Failed の枝を削除 | 網羅性エラー |
| クラス内の独立した where を旧キーワード invariant に変更 | 構文エラー |

## 複数戻り値

[タプルの例](../examples/tuples.uf)に対応します。

| 入力・条件 | 期待結果 |
|---|---|
| ordered(9, 4) | (4, 9)。位置で参照可能 |
| divmod(17, 5) | quotient は 3、remainder は 2。位置 0、1 の値と一致 |
| divmod(-17, 5) と divmod(17, -5) | それぞれ (-4, 3)、(-3, 2) |
| try divmod(1, 0) | タプル全体の生成前に Err |
| divmod の戻り値で位置 2 または未知の名前を参照 | コンパイルエラー |
| 戻り値の要素名が重複、または分解の個数が不一致 | コンパイルエラー |
| divmod の余りを誤って -1 に固定し、呼び出し側が余りを破棄 | 事後条件の違反を検出 |

## 効果の上限と開発用の検査

[除算の例](../examples/effects.uf)では有効な入力で検査の有無によらず同じ結果を返します。

| 入力・条件 | 期待結果 |
|---|---|
| try divide(6, 0) | DivisionByZero を含む Err |
| try checked(6, 0) | どちらのビルドでも PreconditionViolation を含む Err |
| checked の事前条件だけに debug を付ける | 非ゼロを証明できず、両ビルドで空の効果上限に違反 |
| checked の本体を 0 / 1 に変更し、try checked(6, 2) | 開発時は診断して停止し、Err には変換しない。リリース時は成功値 0 |
| debug の条件で Console を使用 | 両ビルドで拒否 |
| 未検証の除数で checked を呼び出す関数に空の効果上限を指定 | 事前条件違反を処理しなければ拒否 |
| 上記の呼び出し元に同じ通常の事前条件を指定 | 非ゼロを利用して受理 |
| MathError だけ許す関数で DivisionByZero が発生し得る | 受理。SystemError が伝播する場合は拒否 |

## 型と効果の組み合わせ

| 入力・条件 | 期待結果 |
|---|---|
| `0.1f64 == 0.1` | 偽。警告は許容し、比較自体は合法 |
| `(int x, int y) a = (10, 20);` から `(int y, int x) b = a;` | 暗黙の名前変更を拒否 |
| 同じ a から `(int y, int x) b = (a.y, a.x);` | b.x は 10、b.y は 20 |
| int を返す readNumber に対し `typeOf(readNumber()) n = 0;` | n は int。入力を読まない |
| apply に、未検証の整数を除数として使う関数を渡す | effectOf(f) に DivisionByZero を含む |
| 失敗なしで 1 増やす親に偶数制約の子を追加 | 契約を維持できない子の宣言を拒否 |
| int の結果と FileRead、FileNotFound、DivisionByZero を持つ式に try | 失敗型は FileNotFound と DivisionByZero の和。FileRead は残る |

## 騎士と魔獣の決闘

[battle.uf](../examples/battle.uf) は、騎士の行動後に生き残った魔獣だけが反撃する例です。回復薬は一度だけ使え、使用したターンにも反撃を受けます。以下はターン終了時の HP です。

| 行動 | 騎士 | 魔獣 | 回復薬 |
|---|---:|---:|---|
| 開始 | 30 | 38 | あり |
| 攻撃 | 19 | 26 | あり |
| 攻撃（分岐点） | 8 | 14 | あり |
| 分岐点から攻撃 | 0 | 2 | あり |
| 分岐点から回復 | 17 | 14 | なし |
| 回復後に攻撃 | 6 | 2 | なし |
| さらに攻撃 | 6 | 0 | なし |

- どちらの分岐を評価しても、元の HP は 8 と 14 のままで回復薬も残る。
- 使い切った回復薬の再使用と決着後の行動は PreconditionViolation。try で捕捉でき、反撃は実行されない。
- 初手の回復は上限 30 で止まり、反撃後の HP は 19。薬は消費する。
- Knight 型の hero は with や heal の後も被ダメージを 4 軽減する。最後の攻撃では反撃がない。

この例では同じクラスの別インスタンスに対する private アクセスと super.incoming を使用します。hero は Knight 型なので、hitBy と heal の結果をそのまま代入するには Self の保証が必要です。

## Self・初期化・デフォルト引数

| 入力・条件 | 期待結果 |
|---|---|
| new Knight() と new Knight(30, 12) | ともに HP 30、攻撃力 12 |
| new Knight(40) | HP 40、攻撃力 12 |
| new Knight(30, 0) | 継承元の InvariantViolation |
| HP 8 の騎士に heal() と heal(5) | 各結果は Knight 型、HP は 28 と 13。元の HP は 8 |
| Fighter 型で参照した騎士の heal() | 静的型は Fighter、具体型は Knight |
| 継承可能な Fighter の Self メソッドで new Fighter(1, 1) を返す | コンパイルエラー |
| scale(_) と scale(3, _) | 前者は倍率を省略し、後者は倍率を引数として残す |
| 既定式が readNumber() のとき、部分適用して2回呼ぶ | 生成時の読み取りは0回、省略した呼び出しごとに1回。明示すれば0回 |
| f(int) と f(int, int = 0) に f(1) | 前者を選択 |
| f(int, int = 0) と f(int, bool = false) に f(1) | 同順位で曖昧なため拒否 |

## HP 表示と定数

[status.uf](../examples/status.uf) の期待出力は次のとおりです。

```text
HP 10/10; OK
HP 5/10; LOW
HP 0/10; KO
Knight: LOW
値を埋め込む例は {hp}
```

| 入力・条件 | 期待結果 |
|---|---|
| status の直前のドキュメントコメント | 説明と 2 つの引数に関する 3 行を保持 |
| `status(5, hp: 7)` | hp の重複で拒否 |
| `status(limit: 10)` | 必須の hp がなく拒否 |
| `status(hp: 11)` | 事前条件違反 |
| `3 in 3..3` と `3 in 3..2` | 真と偽 |
| `const rat bad = 1 / 0;` | 定数の評価失敗としてコンパイル時に拒否 |
| `const int bad = readNumber();` で入力が必要 | 外部効果を必要とするため拒否 |
| `String.format("{1}", 7)` | FormatError |
