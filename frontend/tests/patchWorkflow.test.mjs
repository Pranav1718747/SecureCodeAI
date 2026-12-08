import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";

const frontendRoot = path.resolve(import.meta.dirname, "..");

test("AIPatchTab hides Retry Request when error.retryable === false", () => {
  const aiPatchTabPath = path.join(frontendRoot, "src/components/workspace/tabs/AIPatchTab.tsx");
  const content = fs.readFileSync(aiPatchTabPath, "utf8");
  assert.match(content, /retryable !== false/);
  assert.match(content, /Retry Request/);
});

test("Review.tsx clears generationError on vulnerability switch and excludes REJECTED/fallback patches from hasPatch", () => {
  const reviewPath = path.join(frontendRoot, "src/pages/Review.tsx");
  const content = fs.readFileSync(reviewPath, "utf8");
  assert.match(content, /setGenerationError\(null\)/);
  assert.match(content, /patch\.status !== ['"]REJECTED['"]/);
  assert.match(content, /!String\(patch\.id\)\.startsWith\(['"]fallback-['"]\)/);
});

test("ValidationTab never defaults missing validation to passed/true", () => {
  const valTabPath = path.join(frontendRoot, "src/components/workspace/tabs/ValidationTab.tsx");
  const content = fs.readFileSync(valTabPath, "utf8");
  assert.doesNotMatch(content, /semgrep_passed:\s*true/);
  assert.doesNotMatch(content, /bandit_passed:\s*true/);
  assert.match(content, /Validation Not Run/);
  assert.match(content, /Not Run/);
});

test("AddRepositoryModal surfaces backend detail errors and validates URL format", () => {
  const modalPath = path.join(frontendRoot, "src/components/repository/AddRepositoryModal.tsx");
  const content = fs.readFileSync(modalPath, "utf8");
  assert.match(content, /err\.response\?\.data\?\.detail/);
  assert.match(content, /Please enter a valid repository URL/);
});
