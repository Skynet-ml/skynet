import assert from "node:assert/strict";
import { test } from "node:test";
import * as THREE from "three";

import { bodyDetails } from "./device-scene.ts";

const material = new THREE.MeshBasicMaterial();
const lenses = (group: THREE.Group) =>
  group.children.filter((part) => (part as THREE.Mesh).geometry instanceof THREE.CylinderGeometry);

void test("a phone and a tablet have their own cameras on the back, inside the body", () => {
  for (const [width, height, count] of [[0.92, 2, 2], [1.5, 2, 1]] as const) {
    const group = bodyDetails(width, height, material, material);
    assert.equal(lenses(group).length, count);
    for (const lens of lenses(group)) {
      const box = new THREE.Box3().setFromObject(lens);
      assert.ok(box.max.z < -0.09, "behind the body");
      assert.ok(box.max.x < width / 2 && box.max.y < height / 2);
    }
  }
});

void test("a body on its long side has its keys on the long edges", () => {
  const size = new THREE.Box3().setFromObject(bodyDetails(2, 0.92, material, material)).getSize(new THREE.Vector3());
  assert.ok(size.y > 0.92 && size.y < 1.1);
});
