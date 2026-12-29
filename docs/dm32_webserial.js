// Implémentation Web Serial API du protocole dm32_dump.py (OpenDMR / HR_C7000)
// Compatible Chrome / Edge (HTTPS ou localhost).

const BLOCK = 4096;
const LOAD_ADDRESS = 0x10000;
const BOOT_AREA = 0xC000;
const SLOW_BAUD = 115200;

const BOOT_REQUEST = new Uint8Array([0x02, 0x24, 0x00, 0x03]);
const BOOT_ANSWER  = new Uint8Array([0x02, 0x14, 0x00, 0x03]);
const ACK_OK       = new Uint8Array([0x02, 0x05, 0x00, 0x03]);

const CHIPS = { data: 0, program: 1 };
const SIZES = { 0x14: 1 << 20, 0x15: 2 << 20, 0x18: 16 << 20 };

// Table CRC-32 standard (IEEE 802.3, identique à zlib.crc32)
const CRC_TABLE = (() => {
  const t = new Uint32Array(256);
  for (let i = 0; i < 256; i++) {
    let c = i;
    for (let k = 0; k < 8; k++) {
      c = (c & 1) ? (0xEDB88320 ^ (c >>> 1)) : (c >>> 1);
    }
    t[i] = c >>> 0;
  }
  return t;
})();

export function crc32(bytes) {
  let c = 0xFFFFFFFF;
  for (let i = 0; i < bytes.length; i++) {
    c = CRC_TABLE[(c ^ bytes[i]) & 0xFF] ^ (c >>> 8);
  }
  return (c ^ 0xFFFFFFFF) >>> 0;
}

function u32be(n) {
  return new Uint8Array([(n >>> 24) & 0xFF, (n >>> 16) & 0xFF, (n >>> 8) & 0xFF, n & 0xFF]);
}

function u16be(n) {
  return new Uint8Array([(n >>> 8) & 0xFF, n & 0xFF]);
}

function readU32be(buf, off = 0) {
  return ((buf[off] << 24) | (buf[off + 1] << 16) | (buf[off + 2] << 8) | buf[off + 3]) >>> 0;
}

function readU16be(buf, off = 0) {
  return ((buf[off] << 8) | buf[off + 1]) >>> 0;
}

function concatBytes(...arrays) {
  const total = arrays.reduce((s, a) => s + a.length, 0);
  const out = new Uint8Array(total);
  let pos = 0;
  for (const a of arrays) {
    out.set(a, pos);
    pos += a.length;
  }
  return out;
}

function eqBytes(a, b) {
  if (a.length !== b.length) return false;
  for (let i = 0; i < a.length; i++) if (a[i] !== b[i]) return false;
  return true;
}

function sleep(ms) {
  return new Promise(r => setTimeout(r, ms));
}

class SerialLink {
  constructor(port) {
    this.port = port;
    this.reader = null;
    this.writer = null;
    this.buf = new Uint8Array(0);
    this.baudRate = SLOW_BAUD;
  }

  async open(baudRate = SLOW_BAUD) {
    this.baudRate = baudRate;
    if (this.port.readable || this.port.writable) {
      try { await this.port.close(); } catch {}
    }
    try {
      await this.port.open({ baudRate });
    } catch (err) {
      throw new Error(`Impossible d'ouvrir le port série (${err.message}). Vérifiez que ce n'est pas le câble PL2303 bloqué (COM38) et qu'aucun autre logiciel (CPS, autre onglet) n'utilise le port.`);
    }
    this.reader = this.port.readable.getReader();
    this.writer = this.port.writable.getWriter();
    this.buf = new Uint8Array(0);
  }

  async close() {
    try { if (this.reader) { await this.reader.cancel(); this.reader.releaseLock(); } } catch {}
    try { if (this.writer) { this.writer.releaseLock(); } } catch {}
    this.reader = null;
    this.writer = null;
    try { await this.port.close(); } catch {}
  }

  async write(bytes) {
    await this.writer.write(bytes);
  }

  async readExact(n, timeoutMs = 3000) {
    const deadline = Date.now() + timeoutMs;
    while (this.buf.length < n) {
      const rem = deadline - Date.now();
      if (rem <= 0) break;
      const res = await Promise.race([
        this.reader.read(),
        sleep(rem).then(() => ({ timeout: true })),
      ]);
      if (res.timeout) break;
      if (res.done) break;
      if (res.value && res.value.length) {
        this.buf = concatBytes(this.buf, res.value);
      }
    }
    if (this.buf.length < n) {
      const partial = this.buf;
      this.buf = new Uint8Array(0);
      return partial;
    }
    const out = this.buf.slice(0, n);
    this.buf = this.buf.slice(n);
    return out;
  }

  async drain(quietMs = 500) {
    while (true) {
      const res = await Promise.race([
        this.reader.read(),
        sleep(quietMs).then(() => ({ timeout: true })),
      ]);
      if (res.timeout || res.done) break;
    }
    this.buf = new Uint8Array(0);
  }
}

async function waitForBootloader(link, log) {
  log('>>> switch the radio on now (within 30 s) — allumez la radio sans appuyer sur aucune touche !', 'highlight');
  let seen = new Uint8Array(0);
  const deadline = Date.now() + 30000;
  while (Date.now() < deadline) {
    const b = await link.readExact(1, deadline - Date.now());
    if (b.length === 0) break;
    seen = concatBytes(seen.slice(-3), b);
    if (eqBytes(seen, BOOT_REQUEST)) {
      await link.write(BOOT_ANSWER);
      await sleep(50);
      return;
    }
  }
  throw new Error('Bootloader non détecté (délai 30 s dépassé). Éteignez la radio et réessayez.');
}

async function uploadDumper(link, dumperBytes, log) {
  const pad = (-dumperBytes.length % 256 + 256) % 256;
  const image = pad ? concatBytes(dumperBytes, new Uint8Array(pad)) : dumperBytes;
  log(`Envoi du chargeur RAM (dumper.bin, ${image.length} octets)...`);

  for (let offset = 0; offset < image.length; offset += 256) {
    const block = image.slice(offset, offset + 256);
    const payload = concatBytes(u32be(LOAD_ADDRESS + offset), new Uint8Array([0x00, 0x00, 0x00, 0x40]), block);
    let sum = 0;
    for (let i = 0; i < payload.length; i++) sum = (sum + payload[i]) & 0xFF;
    await link.write(concatBytes(new Uint8Array([0x02, 0x18, sum, 0x03]), payload));
    const ack = await link.readExact(4, 2000);
    if (!eqBytes(ack, ACK_OK)) {
      throw new Error(`Le bootloader a refusé le bloc ${offset / 256}`);
    }
  }

  const entry = u32be(LOAD_ADDRESS);
  let esum = 0;
  for (let i = 0; i < entry.length; i++) esum = (esum + entry[i]) & 0xFF;
  await link.write(concatBytes(new Uint8Array([0x02, 0x1B, esum, 0x03]), entry));
  const ack = await link.readExact(4, 2000);
  if (!eqBytes(ack, ACK_OK)) {
    throw new Error('Le bootloader n’a pas démarré dumper.bin');
  }
}

async function hello(link) {
  const reply = await link.readExact(6, 3000);
  if (reply.length !== 6 || reply[0] !== 0x44 || reply[1] !== 0x4D || reply[2] !== 0x50 || reply[3] !== 0x31) {
    return null;
  }
  return readU16be(reply, 4);
}

async function speedUp(link, divisor, baud, log) {
  if (baud === SLOW_BAUD) return;
  const newDiv = Math.round(divisor * SLOW_BAUD / baud);
  const actual = divisor * SLOW_BAUD / newDiv;
  if (newDiv < 1 || Math.abs(actual - baud) / baud > 0.03) {
    log(`${baud} baud non atteignable, maintien à 115200 baud.`);
    return;
  }
  await link.write(concatBytes(new Uint8Array([0x53]), u16be(newDiv))); // 'S'
  const ack = await link.readExact(1, 2000);
  if (ack.length !== 1 || ack[0] !== 0x53) {
    throw new Error('Pas de réponse au changement de vitesse.');
  }
  const port = link.port;
  await link.close();
  await link.open(baud);
  await sleep(50);
  await link.write(new Uint8Array([0x48])); // 'H'
  const h = await hello(link);
  if (h !== null) {
    await link.write(new Uint8Array([0x59])); // 'Y'
    const y = await link.readExact(1, 2000);
    if (y.length === 1 && y[0] === 0x59) {
      log(`Vitesse série : ${baud} baud (diviseur ${newDiv})`);
      return;
    }
  }
  await link.close();
  await link.open(SLOW_BAUD);
  await sleep(10000);
  await link.drain(500);
  log(`Échec ${baud} baud, retour à 115200 baud.`);
}

async function jedecId(link, chip) {
  await link.write(new Uint8Array([0x49, chip])); // 'I'
  const reply = await link.readExact(4, 3000);
  if (reply.length !== 4 || reply[0] !== 0x49) {
    throw new Error('Pas de réponse à la lecture JEDEC ID');
  }
  return reply.slice(1);
}

async function showProgress(link, doneUnits, totalUnits) {
  await link.write(concatBytes(new Uint8Array([0x50]), u16be(doneUnits), u16be(totalUnits))); // 'P'
  await link.readExact(1, 2000);
}

async function sectorCrcs(link, chip, address, count) {
  const crcs = [];
  while (crcs.length < count) {
    const n = Math.min(64, count - crcs.length);
    await link.write(concatBytes(new Uint8Array([0x43, chip]), u32be(address + crcs.length * BLOCK), u32be(n))); // 'C'
    const reply = await link.readExact(4 * n, 5000);
    if (reply.length !== 4 * n) {
      await link.drain(500);
      continue;
    }
    for (let i = 0; i < n; i++) crcs.push(readU32be(reply, i * 4));
  }
  return crcs;
}

export async function flashChipWebSerial({ port, dumperBytes, chipName, startAddr, fileBytes, baud = 115200, log, onProgress }) {
  const chip = CHIPS[chipName];
  const pad = (-fileBytes.length % BLOCK + BLOCK) % BLOCK;
  const data = pad ? concatBytes(fileBytes, new Uint8Array(pad).fill(0xFF)) : fileBytes;

  const link = new SerialLink(port);
  await link.open(SLOW_BAUD);
  try {
    await waitForBootloader(link, log);
    await uploadDumper(link, dumperBytes, log);
    const divisor = await hello(link);
    if (divisor === null) throw new Error('Le chargeur dumper.bin n’a pas répondu (DMP1).');
    await speedUp(link, divisor, baud, log);

    const ident = await jedecId(link, chip);
    const capByte = ident[2];
    if (!(capByte in SIZES)) throw new Error(`Taille de flash inconnue (JEDEC ${ident[0].toString(16)} ${ident[1].toString(16)} ${capByte.toString(16)})`);
    const maxSize = SIZES[capByte] - startAddr;
    if (data.length > maxSize) throw new Error(`Fichier trop grand (${data.length} > ${maxSize} octets)`);

    const count = data.length / BLOCK;
    const wanted = new Array(count);
    for (let i = 0; i < count; i++) wanted[i] = crc32(data.slice(i * BLOCK, (i + 1) * BLOCK));

    let skip = 0;
    if (chip === CHIPS.program) {
      skip = Math.max(0, Math.min(count, Math.floor((BOOT_AREA - startAddr) / BLOCK)));
    }

    log(`Comparaison de ${count - skip} secteurs (${chipName} à 0x${startAddr.toString(16)})...`);
    let have = await sectorCrcs(link, chip, startAddr, count);
    const todo = [];
    for (let i = skip; i < count; i++) {
      if (have[i] !== wanted[i]) todo.push(i);
    }
    if (todo.length && todo[0] === 0) {
      todo.push(todo.shift());
    }

    log(`${todo.length} secteur(s) à écrire sur ${count - skip}.`);
    onProgress(0, Math.max(todo.length, 1));

    for (let k = 0; k < todo.length; k++) {
      const i = todo[k];
      const address = startAddr + i * BLOCK;
      const sector = data.slice(i * BLOCK, (i + 1) * BLOCK);
      let written = false;
      for (let attempt = 0; attempt < 3; attempt++) {
        await link.write(concatBytes(new Uint8Array([0x58, chip]), u32be(address), sector, u32be(wanted[i]))); // 'X'
        const ans = await link.readExact(1, 5000);
        if (ans.length === 1 && ans[0] === 0x4B) { // 'K'
          written = true;
          break;
        }
        await link.drain(500);
      }
      if (!written) throw new Error(`Échec écriture secteur 0x${address.toString(16)}`);
      await showProgress(link, k + 1, todo.length);
      onProgress(k + 1, todo.length);
    }

    log('Vérification finale des CRC...');
    have = await sectorCrcs(link, chip, startAddr, count);
    for (let i = skip; i < count; i++) {
      if (have[i] !== wanted[i]) {
        throw new Error(`Vérification échouée au secteur 0x${(startAddr + i * BLOCK).toString(16)}`);
      }
    }
    log(`Succès : ${todo.length} secteur(s) écrits, tous les ${count - skip} secteurs vérifiés identiques !`, 'ok');
  } finally {
    await link.close();
  }
}

export async function backupChipWebSerial({ port, dumperBytes, chipName, baud = 115200, log, onProgress }) {
  const chip = CHIPS[chipName];
  const link = new SerialLink(port);
  await link.open(SLOW_BAUD);
  try {
    await waitForBootloader(link, log);
    await uploadDumper(link, dumperBytes, log);
    const divisor = await hello(link);
    if (divisor === null) throw new Error('Le chargeur dumper.bin n’a pas répondu (DMP1).');
    await speedUp(link, divisor, baud, log);

    const ident = await jedecId(link, chip);
    const capByte = ident[2];
    if (!(capByte in SIZES)) throw new Error(`Taille de flash inconnue`);
    const size = SIZES[capByte];
    const count = size / BLOCK;
    const out = new Uint8Array(size);
    log(`Lecture de ${chipName} (${(size / 1048576).toFixed(1)} Mo)...`);

    let n = 0;
    let failures = 0;
    while (n < count) {
      if (failures >= 10) throw new Error(`10 erreurs consécutives à 0x${(n * BLOCK).toString(16)}`);
      const todo = Math.min(64, count - n);
      await link.write(concatBytes(new Uint8Array([0x52, chip]), u32be(n * BLOCK), u32be(todo))); // 'R'
      let good = 0;
      let broken = false;
      for (let b = 0; b < todo; b++) {
        const frame = await link.readExact(1 + BLOCK + 4, 5000);
        if (frame.length !== 1 + BLOCK + 4 || frame[0] !== 0x44) { // 'D'
          broken = true;
          break;
        }
        const blockData = frame.slice(1, 1 + BLOCK);
        const expectedCrc = readU32be(frame, 1 + BLOCK);
        if (crc32(blockData) !== expectedCrc) break;
        out.set(blockData, (n + good) * BLOCK);
        good++;
      }
      if (broken) await link.drain(500);
      failures = good > 0 ? 0 : failures + 1;
      n += good;
      await showProgress(link, n, count);
      onProgress(n, count);
    }
    log(`Lecture ${chipName} terminée (${size} octets).`, 'ok');
    return out;
  } finally {
    await link.close();
  }
}
