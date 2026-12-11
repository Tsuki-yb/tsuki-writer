from pathlib import Path

import pytest
from rdkit import Chem
from rdkit.Chem import rdDepictor

from wordplotter.grbl import GrblConfig, build_gcode
from wordplotter.layout import Block, DocumentInput, LayoutSettings, layout_document
from wordplotter.molecule import molecule_shape


def test_benzene_becomes_single_bond_strokes_with_parallel_double_lines():
    benzene = molecule_shape("c1ccccc1", 42)
    assert benzene.width_mm == pytest.approx(42)
    assert len(benzene.strokes) == 9
    assert all(len(stroke) == 2 for stroke in benzene.strokes)


def test_atom_labels_charges_and_solid_wedge_become_paths():
    ion = molecule_shape("[13CH3][NH3+]")
    assert len(ion.strokes) >= 10
    assert any(len(stroke) > 6 for stroke in ion.strokes)
    wedges = [molecule_shape(smiles) for smiles in ("N[C@H](F)C#N", "N[C@@H](F)C#N")]
    assert wedges[0].strokes != wedges[1].strokes
    assert max(len(stroke) for mol in wedges for stroke in mol.strokes) > 25


@pytest.mark.parametrize("v3000", [False, True])
def test_mol_file_uses_the_existing_layout_and_gcode_paths(tmp_path: Path, v3000):
    source = tmp_path / "acetate.mol"
    molecule = Chem.MolFromSmiles("CC(=O)[O-]")
    rdDepictor.Compute2DCoords(molecule)
    source.write_text(Chem.MolToMolBlock(molecule, forceV3000=v3000), encoding="utf-8")

    drawing = molecule_shape(source, 38)
    assert max(drawing.width_mm, drawing.height_mm) == pytest.approx(38)
    document = DocumentInput((Block(drawing=drawing),))
    result = layout_document(document, LayoutSettings(), lambda _char: None)
    page, = result.pages
    assert len(page.strokes) == len(drawing.strokes)
    assert sum(" Z2.0F" in line for line in build_gcode(page, GrblConfig())) == len(drawing.strokes)


@pytest.mark.parametrize("source", ["", "not-a-molecule", "CC name", "CC>>O", "C" * 151])
def test_bad_smiles_are_rejected(source):
    with pytest.raises(ValueError):
        molecule_shape(source)
