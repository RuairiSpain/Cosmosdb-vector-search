import io

from searchbench.chunking import chunk_document
from searchbench.extract import extract
from searchbench.models import Acl, Block
from searchbench.textnorm import normalise, query_terms


def test_normalise_spanish():
    assert normalise("La Política de Teletrabajo en España") == "politica teletrabajo espana"
    assert query_terms("¿Cuál es la política de vacaciones?", normalised=True) == ["politica", "vacaciones"]


def test_slide_chunks_and_acl_carried():
    acl = Acl(allow={"g:1"})
    blocks = [Block("diapositiva 1", "Objetivos 2026", "Crecer un 10%"), Block("diapositiva 2", "Riesgos", "Tipos de interés")]
    chunks = chunk_document(doc_id="abc", source="sharepoint", name="plan.pptx", path="/p", url="u", modified="",
                            title="Plan comercial", blocks=blocks, acl=acl, kind="pptx")
    assert [c.locator for c in chunks] == ["diapositiva 1", "diapositiva 2"]
    assert chunks[0].text.startswith("Documento: Plan comercial | Objetivos 2026")
    assert chunks[1].id == "abc-00001" and chunks[1].acl is acl


def test_docx_and_pptx_extraction():
    from docx import Document
    from pptx import Presentation
    d = Document()
    d.add_heading("Procedimiento de descuentos", 1)
    d.add_paragraph("Los descuentos superiores al 15% requieren aprobación del director.")
    buf = io.BytesIO(); d.save(buf)
    title, blocks = extract("docx", buf.getvalue())
    assert blocks[0].heading == "Procedimiento de descuentos" and "15%" in blocks[0].text

    p = Presentation()
    s = p.slides.add_slide(p.slide_layouts[1])
    s.shapes.title.text = "Resultados"
    s.placeholders[1].text = "Ventas +12%"
    s.notes_slide.notes_text_frame.text = "Mencionar Andalucía"
    buf = io.BytesIO(); p.save(buf)
    _, blocks = extract("pptx", buf.getvalue())
    assert blocks[0].heading == "Resultados" and "Andalucía" in blocks[0].text


def test_long_section_is_split():
    long = " ".join(f"Frase número {i} sobre contratos." for i in range(400))
    chunks = chunk_document(doc_id="d", source="azurefiles", name="x.docx", path="/x", url="u", modified="",
                            title="T", blocks=[Block("sección: A", "A", long)], acl=Acl(), kind="docx", max_tokens=200)
    assert len(chunks) > 3


def test_oversized_sentence_keeps_document_order():
    from searchbench.chunking import _split_long
    giant = "tabla " * 600
    out = _split_long("Primera frase. " + giant + ". Última frase.", 100, 0)
    assert out[0].startswith("Primera frase") and out[-1].endswith("Última frase.")


def test_docx_content_control_text_is_extracted():
    from docx import Document
    from docx.oxml import OxmlElement
    d = Document()
    p = d.add_paragraph("Texto dentro de un control de contenido")
    sdt, content = OxmlElement("w:sdt"), OxmlElement("w:sdtContent")
    p._p.addprevious(sdt)
    content.append(p._p)
    sdt.append(content)
    buf = io.BytesIO(); d.save(buf)
    _, blocks = extract("docx", buf.getvalue())
    assert "control de contenido" in blocks[0].text
