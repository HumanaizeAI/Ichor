"""Offline checks for numeric inputs and HTML dialogs. Run scripts/gate.py run inputs with CLI_BIN set."""
import json
import unittest

import live
import session


class InputTests(unittest.TestCase):
    def evaluate(self, page, code):
        result = live.run(page, "--eval", """(() => {
          const error = f => { try { f(); } catch (e) { return e.name; } };
          const input = document.querySelector('input'), d = document.querySelector('dialog');
          %s
        })()""" % code)
        self.assertEqual((result.returncode, result.stderr.decode()), (0, ""))
        return json.loads(result.stdout)

    def test_numeric_steps(self):
        got = self.evaluate('<input type=number value=2 min=-1 max=10 step=3>', """
          const out = [input.valueAsNumber];
          let events = 0;
          input.oninput = input.onchange = () => events++;
          input.stepUp(2);
          out.push(input.value, input.defaultValue);
          input.stepUp();
          out.push(input.valueAsNumber);
          input.value = '6';
          input.stepDown(2);
          out.push(input.value);
          input.valueAsNumber = 4;
          input.stepDown(-2);
          out.push(input.value);
          input.stepDown(1000);
          out.push(input.value, events);
          return out;
        """)
        self.assertEqual(got, [2, "8", "2", 8, "2", "8", "-1", 0])

    def test_step_base_precision_and_bounds(self):
        got = self.evaluate('<input type=number value=".05" step=1e-1>', """
          for (let i = 0; i < 1000; i++) input.stepUp();
          const out = [input.value];
          input.stepDown(1000);
          out.push(input.value);
          input.min = '5';
          input.max = '12';
          input.step = '2';
          input.value = '';
          input.stepUp();
          out.push(input.value);
          input.value = '15';
          input.stepUp();
          out.push(input.value);
          input.stepDown();
          out.push(input.value);
          input.min = '13';
          input.stepDown();
          out.push(input.value);
          input.type = 'range';
          input.min = '0';
          input.valueAsNumber = 99;
          input.stepDown();
          return [...out, input.value, input.getAttribute('min')];
        """)
        self.assertEqual(got, ["100.05", "0.05", "5", "15", "11", "11", "10", "0"])

    def test_invalid_steps(self):
        got = self.evaluate('<input type=number step=ANY>', """
          const out = [Number.isNaN(input.valueAsNumber), error(() => input.stepUp())];
          input.value = '0x10';
          out.push(input.value, Number.isNaN(input.valueAsNumber));
          input.step = '-2';
          input.valueAsNumber = 3;
          input.stepDown();
          out.push(input.value, error(() => input.valueAsNumber = Infinity));
          input.valueAsNumber = NaN;
          out.push(input.value);
          input.type = 'text';
          input.value = '7';
          return [...out, Number.isNaN(input.valueAsNumber), error(() => input.stepDown()),
                  error(() => input.valueAsNumber = 1), input.value];
        """)
        self.assertEqual(got, [True, "InvalidStateError", "", True, "2", "TypeError", "", True,
                               "InvalidStateError", "InvalidStateError", "7"])

    def test_calendar_steps(self):
        got = self.evaluate('<input>', """
          const step = (type, value) => {
            input.type = type;
            input.value = value;
            const before = input.valueAsNumber;
            input.stepUp();
            return [before, input.value];
          };
          return [step('date', '2024-02-28'), step('month', '1969-12'), step('time', '01:59'),
                  step('week', '1970-W01'), step('datetime-local', '1970-01-01T23:59')];
        """)
        self.assertEqual(got, [[1709078400000, "2024-02-29"], [-1, "1970-01"], [7140000, "02:00"],
                               [-259200000, "1970-W02"], [86340000, "1970-01-02T00:00"]])

    def test_dialog_modes_and_cleanup(self):
        got = self.evaluate('<section><dialog></dialog></section>', """
          const out = [d instanceof HTMLDialogElement, d.open, d.returnValue];
          d.show();
          d.show();
          out.push(error(() => d.showModal()), d.hasAttribute('open'));
          d.close(42);
          d.close('ignored');
          d.showModal();
          d.showModal();
          out.push(d.returnValue, d.matches(':modal'), error(() => d.show()));
          d.removeAttribute('open');
          d.show();
          d.close();
          d.showModal();
          const section = d.parentNode;
          section.remove();
          out.push(d.open, d.matches(':modal'));
          document.body.append(section);
          out.push(error(() => d.showModal()));
          d.close();
          d.remove();
          out.push(error(() => d.showModal()));
          d.show();
          d.close();
          return [...out, d.open, d.returnValue];
        """)
        self.assertEqual(got, [True, False, "", "InvalidStateError", True, "42", True, "InvalidStateError",
                               True, False, "InvalidStateError", "InvalidStateError", False, "42"])

    def test_dialog_events(self):
        got = self.evaluate('<dialog></dialog>', """
          const log = [];
          d.onclose = e => log.push([e.type, e.cancelable, e.bubbles, d.open, d.returnValue]);
          d.oncancel = e => { log.push([e.type, e.cancelable, e.bubbles]); e.preventDefault(); };
          d.addEventListener('beforetoggle', e => e.preventDefault(), {once:true});
          d.showModal();
          log.push(d.open);
          d.showModal();
          d.requestClose('blocked');
          log.push(d.open, d.returnValue);
          d.oncancel = null;
          d.requestClose('accepted');
          d.close('ignored');
          log.push(d.open, d.returnValue);
          return new Promise(resolve => setTimeout(() => resolve(log), 10));
        """)
        self.assertEqual(got, [False, ["cancel", True, False], True, "", False, "accepted",
                               ["close", False, False, False, "accepted"]])


class DialogSessionTests(session.SessionCase):
    def test_escape_and_dialog_submit(self):
        browser = session.server.Running("serve", "--allow-private-network", "--trusted-origin", self.site.base)
        self.addCleanup(browser.stop)
        tab = self.open(browser, self.site.base + "/count")
        tab.value("""document.body.innerHTML = '<button id="start"></button><dialog><form method="dialog">' +
                     '<button autofocus value="yes"></button></form></dialog><dialog></dialog>';
                     const [a,b] = document.querySelectorAll('dialog');
                     document.querySelector('#start').focus();
                     a.showModal(); b.showModal();
                     b.addEventListener('cancel', e => e.preventDefault(), {once:true}); 1""")
        tab.key("Escape", "Escape")
        self.assertEqual(tab.value("[a.open, b.open]"), [True, True])
        tab.key("Escape", "Escape")
        self.assertEqual(tab.value("[a.open, b.open, a.contains(document.activeElement)]"), [True, False, True])
        tab.value("a.querySelector('button').click(); 1")
        self.assertEqual(tab.value("[a.open, a.returnValue, document.activeElement.id]"), [False, "yes", "start"])
