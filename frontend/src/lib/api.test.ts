import { expect, it } from "vitest";
import { parseJson } from "@/lib/api";

it("keeps every digit of a number that is too long for a browser", () => {
  expect(parseJson('{"id": 1742536478912345678, "ids": [-9007199254740993], "count": 9007199254740991, "supply": 4.2069e23, "text": "1742536478912345678"}')).toEqual({
    id: "1742536478912345678",
    ids: ["-9007199254740993"],
    count: 9007199254740991,
    supply: 4.2069e23,
    text: "1742536478912345678",
  });
  expect(parseJson('{"price": 18.93}')).toEqual({ price: 18.93 });
});
