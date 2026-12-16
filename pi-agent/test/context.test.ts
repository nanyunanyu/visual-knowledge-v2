import assert from "node:assert/strict";
import { test } from "node:test";
import { contextBudget } from "../src/sessions.js";

test("the default context preserves current Agent budgets", () => {
  assert.deepEqual(contextBudget(272000), {
    maxTokens: 16000, reserveTokens: 16384, keepRecentTokens: 20000,
  });
});

test("small model contexts reduce both history and output budgets", () => {
  const budget = contextBudget(8192);
  assert.equal(budget.maxTokens, 2048);
  assert.ok(budget.reserveTokens >= budget.maxTokens);
  assert.ok(budget.reserveTokens + budget.keepRecentTokens < 8192);
});
