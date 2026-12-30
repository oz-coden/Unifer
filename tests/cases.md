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
| E1 | pure な関数内で Console を伴う関数を受け取り実行 | 呼び出しを拒否 |
| E3 | `try (1 / 0)` | DivisionByZero を保持する Err |
| V1 | 偶数制約のある子で親の with による奇数への更新 | InvariantViolation が許可されていれば失敗。失敗禁止なら安全性を証明できない実装を拒否 |
| V2 | [player.uf](../examples/player.uf) | 100、70 の順。最適化で旧値を壊さない |
| F3 | `add(readNumber(), _)` で作った関数を2回実行 | readNumber は生成時の1回だけ |
| S3 | 戻り値が Player の `p.damage(10);` | 暗黙の破棄を拒否 |
| L3 | [tasks.uf](../examples/tasks.uf) で Network が未提供 | try の有無にかかわらず実行前に診断 |
