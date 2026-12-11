// #706 (CEO 2026-12-10): "the error message is showing on the main screen but not on the pop up".
import { act } from "react";
import { createRoot } from "react-dom/client";
import InPopupOrPage, { openPopup } from "./InPopupOrPage";

global.IS_REACT_ACT_ENVIRONMENT = true;

afterEach(() => { document.body.innerHTML = ""; });

function mount(node) {
  const host = document.createElement("main");
  document.body.appendChild(host);
  const root = createRoot(host);
  act(() => root.render(node));
  return { host, root };
}

test("with a pop-up open, the message shows at the top of the pop-up, not on the page", () => {
  document.body.innerHTML = '<div class="fixed inset-0"><div id="panel"><h3>Schedule</h3></div></div>';
  const { host, root } = mount(<InPopupOrPage show="x"><p role="alert">Can't schedule yet</p></InPopupOrPage>);
  const panel = document.getElementById("panel");
  expect(panel.firstChild.textContent).toBe("Can't schedule yet");
  expect(host.textContent).toBe("");
  act(() => root.unmount());
  expect(panel.textContent).toBe("Schedule"); // nothing left behind
});

test("with no pop-up, it shows in place on the page", () => {
  const { host, root } = mount(<InPopupOrPage show="x"><p>Not saved</p></InPopupOrPage>);
  expect(host.textContent).toBe("Not saved");
  act(() => root.unmount());
});

test("the last open pop-up wins, and a hidden one is skipped", () => {
  document.body.innerHTML = '<div role="dialog" id="a"></div><div class="fixed inset-0"><div id="b"></div></div>'
    + '<div role="dialog" id="c" style="display:none"></div>';
  expect(openPopup().id).toBe("b");
});

test("nothing to show renders nothing", () => {
  const { host, root } = mount(<InPopupOrPage show={null}><p>x</p></InPopupOrPage>);
  expect(host.textContent).toBe("");
  act(() => root.unmount());
});
