import assert from "node:assert/strict";
import { validateScript } from "../src/story/scriptValidation";
import littleSeed from "../src/stories/little-seed-script.json";

const copy = () => JSON.parse(JSON.stringify(littleSeed));

assert.deepEqual(validateScript(littleSeed), []);
assert.deepEqual(validateScript(littleSeed, { minLines: 18 }), []);
assert.match(validateScript(littleSeed, { minLines: 50 }).join("\n"), /Needs at least 50 lines/);

const tooThin = copy();
tooThin.scenes = tooThin.scenes.slice(0, 3);
assert.match(validateScript(tooThin, { minLines: 18 }).join("\n"), /Needs at least 18 lines/);

const badCamera = copy();
badCamera.scenes[0].lines[0].camera = "zoomy";
assert.match(validateScript(badCamera).join("\n"), /unknown camera "zoomy"/);

const badAction = copy();
badAction.scenes[0].lines[0].action = "medium";
assert.match(validateScript(badAction).join("\n"), /unknown action "medium"/);

const badCastAction = copy();
badCastAction.scenes[0].lines[0].cast = [{ id: "friend", x: 0.6, action: "medium" }];
assert.match(validateScript(badCastAction).join("\n"), /cast 1 \("friend"\): unknown action "medium"/);

const longLine = copy();
longLine.scenes[0].lines[0].text = "word ".repeat(40);
assert.match(validateScript(longLine).join("\n"), /longer than/);

// The table is kept at home; using its id on the sidewalk corner breaks continuity.
const moved = copy();
moved.scenes[3].lines[0].props = [{ id: "table", type: "flower", x: 0.5, y: 0.76 }];
assert.match(validateScript(moved).join("\n"), /Continuity: "table"/);

console.log("Script validation tests passed");
