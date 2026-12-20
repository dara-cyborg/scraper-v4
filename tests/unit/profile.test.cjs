const assert = require("node:assert/strict");
const test = require("node:test");
const profile = require("../../extension/selectors.json");

test("the extension profile declares valid stream patterns", () => {
  assert.ok(profile.profile_id);
  assert.ok(profile.stream_url_patterns.length);
  for (const pattern of profile.stream_url_patterns) {
    assert.equal(new RegExp(pattern).test("http://localhost/"), false);
  }
});
