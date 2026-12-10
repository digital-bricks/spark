// A PDF's pages as JPEG pictures, for a lesson room's PDF tab (engine/rooms.py, pdf_pages). macOS's own PDFKit, run by
// osascript: nothing to install. Prints {pages, out:[{f, w, h}]} as JSON, or {error}.
//   osascript -l JavaScript pdfpages.js <file.pdf> <out folder> <width px> <at most N pages>
ObjC.import('PDFKit');
ObjC.import('AppKit');
function run(argv) {
  var doc = $.PDFDocument.alloc.initWithURL($.NSURL.fileURLWithPath(argv[0]));
  if (!doc || doc.isNil()) return JSON.stringify({ error: 'not a PDF this Mac can read' });
  if (doc.isLocked) return JSON.stringify({ error: 'the PDF is locked with a password' });
  var n = Number(doc.pageCount), W = Number(argv[2] || 1400), most = Number(argv[3] || 60), out = [];
  for (var i = 0; i < n && i < most; i++) {
    var page = doc.pageAtIndex(i), b = page.boundsForBox($.kPDFDisplayBoxCropBox);
    var w = b.size.width, h = b.size.height;
    if (page.rotation % 180 !== 0) { var x = w; w = h; h = x; }
    var s = W / w, H = Math.round(h * s);
    var img = page.thumbnailOfSizeForBox($.NSMakeSize(W, H), $.kPDFDisplayBoxCropBox);
    var rep = $.NSBitmapImageRep.imageRepWithData(img.TIFFRepresentation);
    var props = $.NSDictionary.dictionaryWithObjectForKey($.NSNumber.numberWithDouble(0.8), $.NSImageCompressionFactor);
    var data = rep.representationUsingTypeProperties($.NSBitmapImageFileTypeJPEG, props);
    var f = argv[1] + '/p' + ('00' + (i + 1)).slice(-3) + '.jpg';
    data.writeToFileAtomically(f, true);
    out.push({ f: f, w: W, h: H });
  }
  return JSON.stringify({ pages: n, out: out });
}
