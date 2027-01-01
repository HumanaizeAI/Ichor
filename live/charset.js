// The live build inserts the same index used for network pages. Each entry is one UTF-16 unit.
function readShiftJis(state, bytes, fatal, end) {
  const index = '//! SHIFT_JIS_INDEX';
  const units = new Uint16Array(bytes.length + 1);
  let count = 0;
  const bad = () => {
    if (fatal) throw new TypeError('the data is not valid Shift_JIS');
    units[count++] = 0xfffd;
  };
  for (let i = 0; i < bytes.length; i++) {
    const b = bytes[i];
    if (state.lead) {
      const lead = state.lead;
      state.lead = 0;
      if (b >= 0x40 && b <= 0xfc && b !== 0x7f) {
        const row = lead - (lead < 0xa0 ? 0x81 : 0xc1);
        const column = b - (b < 0x7f ? 0x40 : 0x41);
        const unit = index.charCodeAt(row * 188 + column);
        if (unit !== 0xfffd) {
          units[count++] = unit;
          continue;
        }
      }
      bad();
      if (b < 0x80) i--; // Invalid pairs cannot swallow ASCII delimiters.
    } else if (b <= 0x80) units[count++] = b;
    else if (b >= 0xa1 && b <= 0xdf) units[count++] = 0xff61 + b - 0xa1;
    else if ((b >= 0x81 && b <= 0x9f) || (b >= 0xe0 && b <= 0xfc)) state.lead = b;
    else bad();
  }
  if (end && state.lead) {
    state.lead = 0;
    bad();
  }
  return units.subarray(0, count);
}
