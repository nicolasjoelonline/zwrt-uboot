#!/usr/bin/env python3
"""Offline single-slot install simulation helper for CMDC HX5-9saLite.

Two subcommands:

  make <out.bin>
      Build a synthetic 2 MiB mtd1 (boot partition) fixture that reproduces the
      real HX5-9saLite layout (stock Stage-1 "133s", plaintext ZXBOOT Stage-2
      ending at 0x126660, 0xFF gap, 512 KiB stock env @0x180000 with a valid
      little-endian CRC32 and bootcmd=zxboot). All identifying values are
      dummies.

  check <fixture.bin> <sim_out.bin> <uimg>
      Verify the installer's --sim-file output byte by byte: stock boot chain
      untouched, .uimg verbatim at Slot A 0x140000, rest of the slot 0xFF,
      env rewritten with a valid CRC and a chainload bootcmd that still falls
      back to the stock `zxboot`.
"""
import struct
import sys
import zlib

TOTAL = 0x200000
S1_OFF = 0x000000
S2_OFF = 0x020000
S2_END = 0x126660
SLOT_A = 0x140000
ENV_OFF = 0x00180000
ENV_SIZE = 0x00080000

ENV_LINES = [
    'baudrate=115200',
    'bootargs=console=ttyAMA0,115200n8 rdinit=/sbin/init',
    'bootcmd=zxboot',
    'bootdelay=1',
    'ethact=eth0',
    'ethaddr=00:29:47:00:00:01',
    'ipaddr=192.168.1.1',
    'mtdids=nand0=spi-nand0',
    'mtdparts=mtdparts=spi-nand0:2048k@0x0(boot),'
    '32768k@0x200000(kernel0),32768k@0x2200000(kernel1),'
    '6144k@0x4200000(others),4096k@0x4800000(parameter tags),'
    '8192k@0x4c00000(usercfg),4096k@0x5400000(middleware),'
    '4096k@0x5800000(wlan),2048k@0x5c00000(phoneapp0),'
    '46080k@0x6000000(osgi0),70656k@0xba00000(plugin_data),'
    '46080k@0x8d00000(osgi1),2048k@0x5e00000(phoneapp1),'
    '1024k@0xff00000(GN25L95_datas)',
    'serverip=192.168.1.100',
    'stderr=serial',
    'stdin=serial',
    'stdout=serial',
]


def cmd_make(argv):
    out = argv[0] if argv else '/tmp/hx5_boot_fixture.bin'
    buf = bytearray(b'\xff' * TOTAL)

    # stock Stage-1 header
    buf[S1_OFF:S1_OFF + 0x10] = bytes(range(0x10))
    buf[S1_OFF + 0x10:S1_OFF + 0x14] = b'133s'
    buf[S1_OFF + 0x14:S1_OFF + 0x18] = struct.pack('<I', 0xA000)
    buf[0x10000:0x20000] = b'\x00' * 0x10000

    # stock plaintext ZXBOOT Stage-2 (no nested "133s", no "bootzpon")
    stage2 = bytearray(b'\xa5' * (S2_END - S2_OFF))
    for i, tag in enumerate((b'ZXBOOT', b'bootm', b'nand read')):
        off = 0x100 + i * 0x40
        stage2[off:off + len(tag)] = tag
    buf[S2_OFF:S2_END] = stage2

    # stock 512 KiB env
    payload = b'\x00'.join(line.encode() for line in ENV_LINES) + b'\x00\x00'
    env_data = payload + b'\x00' * (ENV_SIZE - 4 - len(payload))
    crc = zlib.crc32(env_data) & 0xFFFFFFFF
    buf[ENV_OFF:ENV_OFF + 4] = struct.pack('<I', crc)
    buf[ENV_OFF + 4:ENV_OFF + ENV_SIZE] = env_data

    with open(out, 'wb') as fh:
        fh.write(buf)
    print('fixture     : %s (%d B)' % (out, len(buf)))
    print('stage1      : "133s" @0x10 len=0x%06x' % 0xA000)
    print('stage2      : 0x%06x..0x%06x plaintext ZXBOOT' % (S2_OFF, S2_END))
    print('empty gap   : 0x%06x..0x%06x all 0xFF' % (S2_END, ENV_OFF))
    print('env         : 0x%06x..0x%06x crc32=0x%08x vars=%d bootcmd=zxboot'
          % (ENV_OFF, ENV_OFF + ENV_SIZE, crc, len(ENV_LINES)))
    return 0


def cmd_check(argv):
    if len(argv) < 3:
        print('usage: check <fixture.bin> <sim_out.bin> <uimg>', file=sys.stderr)
        return 2
    src_path, out_path, uimg_path = argv[:3]
    src = open(src_path, 'rb').read()
    out = open(out_path, 'rb').read()
    uimg = open(uimg_path, 'rb').read()

    fails = []

    def check(name, ok, detail=''):
        print('  [%s] %s%s' % ('PASS' if ok else 'FAIL', name,
                               (' - ' + detail) if detail else ''))
        if not ok:
            fails.append(name)

    print('fixture = %s (%d B)' % (src_path, len(src)))
    print('sim_out = %s (%d B)' % (out_path, len(out)))
    print('uimg    = %s (%d B)' % (uimg_path, len(uimg)))
    check('output size unchanged', len(out) == len(src) == TOTAL)

    head_ok = out[:SLOT_A] == src[:SLOT_A]
    check('stock Stage-1/Stage-2 [0x000000..0x140000) untouched', head_ok)
    if not head_ok:
        first = next(i for i in range(min(len(src), len(out))) if out[i] != src[i])
        print('        first differing byte at 0x%06x' % first)

    slot_end = SLOT_A + len(uimg)
    check('Slot A carries the .uimg verbatim', out[SLOT_A:slot_end] == uimg,
          '%d B at 0x%06x' % (len(uimg), SLOT_A))
    pad = out[slot_end:ENV_OFF]
    check('Slot A tail 0xFF padded', set(pad) <= {0xFF},
          '%d B 0x%06x..0x%06x' % (len(pad), slot_end, ENV_OFF))

    env = out[ENV_OFF:TOTAL]
    crc_le = struct.unpack('<I', env[:4])[0]
    crc_be = struct.unpack('>I', env[:4])[0]
    calc = zlib.crc32(env[4:]) & 0xFFFFFFFF
    check('env CRC32 valid', calc in (crc_le, crc_be),
          'stored=0x%08x calc=0x%08x' % (crc_le, calc))

    data = env[4:]
    end = data.find(b'\x00\x00')
    txt = data[:end if end > 0 else len(data)].decode('latin1')
    pairs = dict(p.split('=', 1) for p in txt.split('\x00') if '=' in p)
    print('  env vars: %s' % ', '.join(sorted(pairs)))
    bootcmd = pairs.get('bootcmd', '')
    check('bootcmd = run ub_boot;<stock>', 'run ub_boot' in bootcmd and 'zxboot' in bootcmd,
          repr(bootcmd))
    check('ub_orig_bootcmd preserved', pairs.get('ub_orig_bootcmd', '').strip() == 'zxboot',
          repr(pairs.get('ub_orig_bootcmd')))
    check('ub_a references slot 0x140000', '0x140000' in pairs.get('ub_a', ''),
          repr(pairs.get('ub_a')))

    print()
    if fails:
        print('RESULT: FAIL (%d checks): %s' % (len(fails), ', '.join(fails)))
        return 1
    print('RESULT: PASS - simulated single-slot install matches the design')
    return 0


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    cmd, rest = sys.argv[1], sys.argv[2:]
    if cmd == 'make':
        return cmd_make(rest)
    if cmd == 'check':
        return cmd_check(rest)
    print('unknown subcommand: %s' % cmd, file=sys.stderr)
    return 2


if __name__ == '__main__':
    sys.exit(main())
