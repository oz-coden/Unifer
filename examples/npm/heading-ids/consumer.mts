import { headingIds } from "@example/heading-ids";

function check(input: readonly string[], expected: readonly string[]) {
    const original = JSON.stringify(input);
    const actual = headingIds(input);
    if (JSON.stringify(actual) !== JSON.stringify(expected) ||
        new Set(actual).size !== actual.length || original !== JSON.stringify(input)) {
        throw new Error(JSON.stringify({ input, expected, actual }));
    }
    console.log(actual);
}

check([], []);
check(["Intro", "Intro 2", "Intro"], ["intro", "intro-2", "intro-3"]);
check(["設定", "設定", "設定"], ["設定", "設定-2", "設定-3"]);
check([" Hello World ", "helloWorld", "hello-world"], ["hello-world", "hello-world-2", "hello-world-3"]);
check(["---", "  ", "Section"], ["section", "section-2", "section-3"]);
check(["A", "A", "A-2", "A"], ["a", "a-2", "a-2-2", "a-3"]);

if (false) {
    // @ts-expect-error The public function only accepts strings.
    headingIds([123]);
    // @ts-expect-error The returned array is read-only.
    headingIds(["one"]).push("two");
}
