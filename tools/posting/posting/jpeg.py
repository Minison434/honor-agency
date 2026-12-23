"""Разбор JPEG по маркерам, без внешних библиотек. Не JPEG или не подходит — JpegError."""

SOF_OK = (0xC0, 0xC1, 0xC2)
SOF_OTHER = (0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF)


class JpegError(Exception):
    pass


def _skip_entropy(data, pos):
    """После SOS: данные сжатия. Возвращает позицию следующего настоящего маркера."""
    j = pos
    while True:
        j = data.find(b"\xff", j)
        if j < 0 or j + 1 >= len(data):
            raise JpegError("JPEG обрывается в данных изображения")
        nxt = data[j + 1]
        if nxt == 0x00 or nxt == 0xFF or 0xD0 <= nxt <= 0xD7:
            j += 1
            continue
        return j


def parse_jpeg(data):
    """Возвращает (width, height). Поддерживаются SOF0/SOF1/SOF2, 1 или 3 компоненты."""
    n = len(data)
    if n < 4 or data[:2] != b"\xff\xd8":
        raise JpegError("не JPEG: нет SOI")
    if data[-2:] != b"\xff\xd9":
        raise JpegError("не JPEG: файл не заканчивается EOI")
    sof = None
    pos = 2
    while True:
        if pos + 1 >= n:
            raise JpegError("JPEG обрывается посреди маркеров")
        if data[pos] != 0xFF:
            raise JpegError("JPEG: битая структура маркеров")
        m = data[pos + 1]
        if m == 0xFF:
            pos += 1
            continue
        if m == 0x00:
            raise JpegError("JPEG: битый маркер")
        if m == 0xD9:
            break
        if m == 0xD8 or m == 0x01 or 0xD0 <= m <= 0xD7:
            pos += 2
            continue
        if pos + 4 > n:
            raise JpegError("JPEG обрывается в заголовке сегмента")
        length = (data[pos + 2] << 8) | data[pos + 3]
        if length < 2 or pos + 2 + length > n:
            raise JpegError("JPEG: битая длина сегмента")
        seg = data[pos + 4:pos + 2 + length]
        if m == 0xE2 and seg[:4] == b"MPF\x00":
            raise JpegError("MPO-файл не поддерживается")
        if m in SOF_OK:
            if sof is None:
                if len(seg) < 6:
                    raise JpegError("JPEG: короткий SOF")
                h = (seg[1] << 8) | seg[2]
                w = (seg[3] << 8) | seg[4]
                sof = (w, h, seg[5])
        elif m in SOF_OTHER:
            raise JpegError("неподдерживаемый тип JPEG (SOF {:#x})".format(m))
        pos += 2 + length
        if m == 0xDA:
            if sof is None:
                raise JpegError("JPEG: SOS до SOF")
            pos = _skip_entropy(data, pos)
    if sof is None:
        raise JpegError("JPEG: нет SOF0/SOF1/SOF2")
    w, h, comps = sof
    if comps == 4:
        raise JpegError("CMYK не поддерживается")
    if comps not in (1, 3):
        raise JpegError("JPEG: число компонент {} не поддерживается".format(comps))
    if w <= 0 or h <= 0:
        raise JpegError("JPEG: нулевой размер")
    return w, h
