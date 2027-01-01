// document.cookie for the page's own document. Blood holds the cookies and applies the rules.
{
  const clock = Date.now; // Taken before page scripts can replace it.
  const seconds = () => `${Math.floor(clock() / 1000)}`;
  Object.defineProperty(Document.prototype, 'cookie', {
    configurable: true,
    enumerable: true,
    get() { return this === document ? withText('cookie', 0, seconds()) : ''; },
    set(value) { if (this === document) withText('setCookie', 0, value, seconds()); },
  });
}
