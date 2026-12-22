from PIL import Image, ImageDraw

from comic_helper import pdf


def test_reines_weiss_um_das_heft_wird_entfernt_staub_stoert_nicht():
    page = Image.new("RGB", pdf.A4_PX, "white")
    ImageDraw.Draw(page).rectangle((400, 500, 1199, 1599), fill=(200, 40, 40))
    page.putpixel((50, 50), (0, 0, 0))  # dust speck outside the comic is ignored
    out, verfahren = pdf.freistellen(page)
    # exact white is removed; whether it is a comic or an uploaded photo, the frame from the model decides the rest
    assert verfahren == "keins" and abs(out.width - 800) <= 2 and abs(out.height - 1100) <= 2
    out, verfahren = pdf.freistellen(page, box=[0, 0, 1, 1], rand=0.03)
    assert verfahren == "ki" and abs(out.width - (800 + 2 * 33)) <= 3


def test_fast_weisses_cover_bleibt_ganz():
    page = Image.new("RGB", pdf.A4_PX, "white")
    ImageDraw.Draw(page).rectangle((700, 1000, 799, 1099), fill=(0, 0, 0))  # small logo on a white cover
    assert pdf.freistellen(page) == (page, "keins")
    white = Image.new("RGB", (100, 100), "white")
    assert pdf.freistellen(white) == (white, "keins")


# --- freistellen: cut the comic out, same white margin all around (ADR-0007) --------------------------------
import random  # noqa: E402

from PIL import ImageChops  # noqa: E402


def noise(size, seed=1, lo=0, hi=255):
    rnd = random.Random(seed)
    im = Image.new("RGB", size)
    im.putdata([(rnd.randint(lo, hi), rnd.randint(lo, hi), rnd.randint(lo, hi)) for _ in range(size[0] * size[1])])
    return im


def comic(size=(300, 400)):
    return noise(size, seed=7)   # busy, colourful cover art


def on_backdrop(color, size=(600, 700), at=(150, 140), jitter=6, comic_size=(300, 400)):
    bg = noise(size, seed=3, lo=0, hi=jitter)        # slight sensor noise on the backdrop
    bg = Image.eval(bg, lambda v: v)                  # copy
    tinted = Image.new("RGB", size, color)
    page = ImageChops.add(tinted, bg)
    page.paste(comic(comic_size), at)
    return page


def white_border_ok(im, r):
    px = im.load()
    w, h = im.size
    return all(px[x, y] == (255, 255, 255) for x, y in ((r // 2, r // 2), (w - 1 - r // 2, h // 2), (w // 2, h - 1 - r // 2)))


def test_freistellen_auf_dunkler_unterlage_mit_gleichem_weissen_rand():
    out, verfahren = pdf.freistellen(on_backdrop((40, 40, 40)), rand=0.03)
    r = round(0.03 * 400)
    assert verfahren == "unterlage"
    assert abs(out.width - (300 + 2 * r)) <= 4 and abs(out.height - (400 + 2 * r)) <= 4
    assert white_border_ok(out, r)


def test_freistellen_auf_weissem_scanner_hintergrund():
    # A4 at 100 dpi, a comic covering a good third of the page like a real Heft on the scanner bed
    page = on_backdrop((240, 240, 240), size=(827, 1169), at=(160, 230), comic_size=(500, 700))
    out, verfahren = pdf.freistellen(page, rand=0.03)
    assert verfahren == "unterlage" and abs(out.width - (500 + 2 * 21)) <= 4


def test_unruhiger_hintergrund_bleibt_ungeschnitten():
    page = noise((600, 700), seed=11)
    page.paste(comic(), (150, 140))
    out, verfahren = pdf.freistellen(page)
    assert verfahren == "keins" and out.size == (600, 700)


def test_unruhiger_hintergrund_mit_ki_rahmen_wird_nach_dem_rahmen_geschnitten():
    page = noise((600, 700), seed=11)
    page.paste(comic(), (150, 140))
    box = [150 / 600, 140 / 700, 450 / 600, 540 / 700]
    out, verfahren = pdf.freistellen(page, box=box, rand=0.03)
    mx, my = round(pdf.BOX_MARGIN * 600), round(pdf.BOX_MARGIN * 700)   # safety margin on each side
    r = round(0.03 * (400 + 2 * my))
    assert verfahren == "ki"
    assert abs(out.width - (300 + 2 * mx + 2 * r)) <= 6 and abs(out.height - (400 + 2 * my + 2 * r)) <= 6
    assert white_border_ok(out, r)


def test_ungueltiger_ki_rahmen_wird_ignoriert():
    page = noise((600, 700), seed=11)
    for box in ([0.6, 0.2, 0.4, 0.8], [0.1, 0.1, 0.12, 0.12], [-1, 0, 2, 1], None, [0.1, 0.2]):
        assert pdf.freistellen(page, box=box)[1] == "keins"


def test_reines_weiss_vom_a4_hochladen_wird_vorher_entfernt():
    # upload path: a photo with room in the background, centred on an exact-white A4 page
    # photos_to_scan_pdf scales the photo to fill the page (here A4 at 100 dpi)
    photo = noise((800, 1000), seed=11)
    page = Image.new("RGB", (827, 1169), "white")
    page.paste(photo, (13, 84))
    out, verfahren = pdf.freistellen(page)
    assert verfahren == "keins" and out.size == (800, 1000)   # the model then sees the photo and gives the frame


def test_fast_weisses_cover_auf_weisser_seite_wird_nicht_zerschnitten():
    page = Image.new("RGB", pdf.A4_PX, (245, 245, 245))
    page.paste(Image.new("RGB", (60, 20), "black"), (800, 1100))   # only a small title is darker
    assert pdf.freistellen(page)[1] == "keins"


def test_drehen_im_uhrzeigersinn():
    im = Image.new("RGB", (4, 2), "white")
    im.putpixel((0, 0), (255, 0, 0))                       # top left
    assert pdf.drehen(im, 90).size == (2, 4) and pdf.drehen(im, 90).getpixel((1, 0)) == (255, 0, 0)   # -> top right
    assert pdf.drehen(im, 180).getpixel((3, 1)) == (255, 0, 0)
    assert pdf.drehen(im, 270).getpixel((0, 3)) == (255, 0, 0)
    assert pdf.drehen(im, 0) is im and pdf.drehen(im, None) is im and pdf.drehen(im, 45) is im


def test_lockerer_ki_rahmen_wird_an_der_unterlage_enger_geschnitten():
    page = noise((800, 900), seed=11)                       # busy room: no backdrop at the image border
    page.paste(Image.new("RGB", (500, 600), (225, 215, 195)), (100, 100))   # calm table
    page.paste(comic(), (200, 200))                         # comic on the table
    box = [130 / 800, 130 / 900, 570 / 800, 670 / 900]      # frame lies on the table around the comic
    out, verfahren = pdf.freistellen(page, box=box, rand=0.03)
    assert verfahren == "ki" and out.width < 300 + 2 * 60   # table is trimmed away (the loose frame alone gives about 530)


def test_unterlage_mit_lichtverlauf_wird_freigestellt():
    page = Image.new("RGB", (600, 700))
    for y in range(700):                                    # table lit from the top: light to dark
        page.paste((225 - y // 18, 198 - y // 18, 176 - y // 18), (0, y, 600, y + 1))
    page.paste(comic(), (150, 140))
    out, verfahren = pdf.freistellen(page, rand=0.03)
    assert verfahren == "unterlage" and abs(out.width - (300 + 2 * 12)) <= 8


def _pdf_of_photos(size, n=2):
    import io

    import img2pdf
    buf = io.BytesIO()
    Image.new("RGB", size, (60, 60, 60)).save(buf, "JPEG")
    return img2pdf.convert([buf.getvalue()] * n)  # like the camera station: photos embedded as they are


def test_kamera_pdf_wird_nicht_auf_200_dpi_aufgeblasen():
    # photo-sized pages (2056 x 3088 pt) rendered at 200 dpi were 5711 x 8578 px and ran the helper out of memory
    pages = pdf.render_pages(_pdf_of_photos((2056, 3088)))
    assert len(pages) == 2
    assert max(pages[0].size) <= pdf.MAX_RENDER_EDGE + 2 and max(pages[0].size) >= 3000  # about the photo's own pixels


def test_a4_scan_bleibt_bei_200_dpi():
    import io
    buf = io.BytesIO()
    Image.new("RGB", pdf.A4_PX, "white").save(buf, "JPEG", dpi=(200, 200))
    pages = pdf.render_pages(__import__("img2pdf").convert([buf.getvalue()] * 2))
    assert abs(pages[0].width - pdf.A4_PX[0]) <= 2 and abs(pages[0].height - pdf.A4_PX[1]) <= 2
