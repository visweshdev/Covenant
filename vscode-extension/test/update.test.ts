import assert from "node:assert/strict";
import { test } from "node:test";
import { describeUpdateNotice } from "../src/update";

test("describeUpdateNotice reports background update once and then stays quiet", () => {
  const seen = new Set<string>();
  const info = {
    current: "0.1.4",
    latest: "0.1.4",
    auto_update: true,
    install_method: "pipx",
    updated_from: "0.1.3",
  };
  const first = describeUpdateNotice(info, seen);
  assert.ok(first);
  assert.equal(first.kind, "updated");
  assert.match(first.message, /0\.1\.3.*0\.1\.4/);
  assert.equal(first.action, undefined);

  seen.add(first.key);
  assert.equal(describeUpdateNotice(info, seen), undefined);
});

test("describeUpdateNotice offers Update Now when auto-update is off and a newer release exists", () => {
  const seen = new Set<string>();
  const info = {
    current: "0.1.3",
    latest: "0.1.4",
    auto_update: false,
    install_method: "pipx",
    updated_from: null,
  };
  const notice = describeUpdateNotice(info, seen);
  assert.ok(notice);
  assert.equal(notice.kind, "available");
  assert.equal(notice.action, "Update Now");
  assert.match(notice.message, /0\.1\.4/);

  seen.add(notice.key);
  assert.equal(describeUpdateNotice(info, seen), undefined);
});

test("describeUpdateNotice omits Update Now for externally managed Pythons and stays quiet for editable or up-to-date installs", () => {
  const seen = new Set<string>();
  const external = describeUpdateNotice(
    { current: "0.1.3", latest: "0.1.4", auto_update: false, install_method: "external", updated_from: null },
    seen,
  );
  assert.ok(external);
  assert.equal(external.kind, "available");
  assert.equal(external.action, undefined);

  assert.equal(
    describeUpdateNotice(
      { current: "0.1.3", latest: "0.1.4", auto_update: false, install_method: "editable", updated_from: null },
      seen,
    ),
    undefined,
  );
  assert.equal(
    describeUpdateNotice(
      { current: "0.1.4", latest: "0.1.3", auto_update: false, install_method: "pipx", updated_from: null },
      seen,
    ),
    undefined,
  );
  assert.equal(
    describeUpdateNotice(
      { current: "0.1.3", latest: "0.1.4", auto_update: true, install_method: "pipx", updated_from: null },
      seen,
    ),
    undefined,
  );
});
