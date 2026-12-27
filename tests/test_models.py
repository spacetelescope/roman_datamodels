import datetime
import gc
from contextlib import nullcontext
from copy import deepcopy

import asdf
import numpy as np
import pytest
from asdf.exceptions import ValidationError
from astropy import coordinates
from astropy import units as u
from astropy.modeling import models
from astropy.time import Time
from gwcs import coordinate_frames
from gwcs.wcs import WCS
from numpy.testing import assert_array_equal

from roman_datamodels import datamodels
from roman_datamodels._stnode import (
    CalLogs,
    DNode,
    IndividualImageMeta,
    LNode,
    MosaicAssociations,
    Observation,
    OutlierDetection,
    Resample,
    SkyBackground,
    SourceCatalog,
    WfiImage,
    WfiWcs,
)
from roman_datamodels._stnode._registry import NODE_CLASSES_BY_TAG
from roman_datamodels._stnode._tagged import _NO_VALUE
from roman_datamodels.datamodels._core import DEFAULT_ARRAY_INLINE_THRESHOLD
from roman_datamodels.testing import assert_node_equal, assert_node_is_copy

from .conftest import MANIFESTS

# Nodes for metadata schema that do not contain any archive_catalog keywords
NODES_LACKING_ARCHIVE_CATALOG = [
    CalLogs,
    OutlierDetection,
    MosaicAssociations,
    IndividualImageMeta,
    Resample,
    SkyBackground,
    SourceCatalog,
    WfiWcs,
]


def datamodel_names():
    names = []

    extension_manager = asdf.AsdfFile().extension_manager
    for manifest in MANIFESTS:
        for tag in manifest["tags"]:
            schema_uri = extension_manager.get_tag_definition(tag["tag_uri"]).schema_uris[0]
            schema = asdf.schema.load_schema(schema_uri, resolve_references=True)

            if not (datamodel_name := schema.get("datamodel_name")):
                continue

            if datamodel_name == "AssociationsModel":
                continue

            names.append(datamodel_name)

    return names


@pytest.mark.parametrize("name", datamodel_names())
def test_datamodel_exists(name):
    """
    Confirm that a datamodel exists for every schema indicating that it is a datamodel
    """
    assert hasattr(datamodels, name)


@pytest.mark.parametrize("model", datamodels.MODEL_REGISTRY.values())
def test_node_type_matches_model(model):
    """
    Test that the _node_type listed for each model is what is listed in the schema
    """
    node_type = model._node_type
    node = node_type.create_fake_data()
    schema = node.get_schema()
    name = schema["datamodel_name"]

    assert model.__name__ == name


@pytest.mark.parametrize("model", datamodels.MODEL_REGISTRY.values())
def test_model_schemas(model):
    extension_manager = asdf.AsdfFile().extension_manager
    tag_uris = {
        tag.tag_uri
        for extension in extension_manager.extensions
        for tag in extension.tags
        if asdf.util.uri_match(model._node_type._pattern, tag.tag_uri)
    }

    assert tag_uris
    for tag_uri in sorted(tag_uris):
        instance = model.create_fake_data(tag=tag_uri)
        asdf.schema.load_schema(instance.schema_uri)


@pytest.mark.parametrize("node, model", datamodels.MODEL_REGISTRY.items())
@pytest.mark.parametrize("method", ["info", "search", "schema_info"])
def test_model_asdf_operations(node, model, method):
    """
    Test the decorator for asdf operations on models when an empty initial model
    which is then filled.
    """
    # Create an empty model
    mdl = model()
    assert isinstance(mdl._instance, node)

    # Fill the model with data, but no asdf file is present
    mdl._instance = node.create_fake_data()
    assert mdl._asdf is None

    # Run the method we wish to test (it should fail with warning or error
    # if something is broken)
    getattr(mdl, method)()

    # Show that mdl._asdf is now set
    assert mdl._asdf is not None


# Testing core schema
def test_core_schema(tmp_path):
    # Set temporary asdf file
    file_path = tmp_path / "test.asdf"

    wfi_image = WfiImage.create_fake_data(shape=(8, 8))
    with asdf.AsdfFile() as af:
        af.tree = {"roman": wfi_image}

        # Test telescope name
        with pytest.raises(ValidationError):
            # The error should be raised by the first statement,
            # but a bug in asdf is preventing it.  Including both
            # in the pytest.raises context will allow the test
            # to pass both before and after the asdf bug is fixed.
            af.tree["roman"].meta.telescope = "NOTROMAN"
            af.write_to(file_path)

        af.tree["roman"].meta["telescope"] = "NOTROMAN"
        with pytest.raises(ValidationError):
            af.write_to(file_path)
        af.tree["roman"].meta.telescope = "ROMAN"
        # Test origin name
        with pytest.raises(ValidationError):
            # See note above for explanation of why both
            # statements are included in the context here.
            af.tree["roman"].meta.origin = "OriginValueThatIsTooLong"
            af.write_to(file_path)
        af.tree["roman"].meta["origin"] = "OriginValueThatIsTooLong"
        with pytest.raises(ValidationError):
            af.write_to(file_path)
        af.tree["roman"].meta.origin = "IPAC/SSC"
        af.tree["roman"].meta.origin = "STSCI/SOC"

        af.write_to(file_path)
    # Now mangle the file
    with open(file_path, "rb") as fp:
        fcontents = fp.read()
    romanloc = fcontents.find(bytes("ROMAN", "utf-8"))
    newcontents = fcontents[:romanloc] + bytes("X", "utf-8") + fcontents[romanloc + 1 :]
    with open(file_path, "wb") as fp:
        fp.write(newcontents)

    with asdf.config_context() as cfg:
        cfg.validate_on_read = True
        with pytest.raises(ValidationError):
            with datamodels.open(file_path) as model:
                pass

    with asdf.config_context() as cfg:
        cfg.validate_on_read = False
        # Filename mismatch warning, because did not save through datamodel to_asdf method
        with pytest.warns(datamodels.FilenameMismatchWarning), datamodels.open(file_path) as model:
            assert model.meta.telescope == "XOMAN"


def test_add_model_attribute(tmp_path):
    # First make test reference file
    file_path = tmp_path / "testreadnoise.asdf"
    file_path2 = tmp_path / "testreadnoise2.asdf"

    readnoise = datamodels.ReadnoiseRefModel.create_fake_data()
    readnoise.save(file_path)

    with datamodels.open(file_path) as readnoise:
        readnoise["new_attribute"] = 77
        assert readnoise.new_attribute == 77
        with pytest.raises(ValueError):
            readnoise["_underscore"] = "bad"
        readnoise.save(file_path2)

    with datamodels.open(file_path2) as readnoise2:
        assert readnoise2.new_attribute == 77
        readnoise2.new_attribute = 88
        assert readnoise2.new_attribute == 88
        readnoise2.data = "bad_data_value"
        with pytest.raises(ValidationError):
            readnoise2.validate()


def test_model_subscribable(tmp_path):
    """
    Test that __getitem__ exists
    """
    file_path = tmp_path / "testreadnoise.asdf"

    readnoise = datamodels.ReadnoiseRefModel.create_fake_data(shape=(8, 8))
    readnoise.save(file_path)
    with datamodels.open(file_path) as readnoise:
        assert readnoise["data"].shape == (8, 8)
        assert readnoise.data is readnoise["data"]


# Test that attributes can be assigned object instances without raising exceptions
# unless they don't match the corresponding tag
def test_node_assignment():
    """Test round trip attribute access and assignment"""
    wfi_image = datamodels.ImageModel.create_fake_data()
    exposure = wfi_image.meta.exposure
    assert isinstance(exposure, DNode)
    wfi_image.meta.exposure = exposure
    assert isinstance(wfi_image.meta.exposure, DNode)

    # The following tests that supplying a LNode passes validation.
    rampmodel = datamodels.RampModel.create_fake_data()
    rampmodel.meta.exposure.read_pattern = [1, 2, 3]
    assert isinstance(rampmodel.meta.exposure.read_pattern[1:], LNode)

    # Test that supplying a DNode passes validation
    darkmodel = datamodels.DarkRefModel.create_fake_data()
    darkexp = darkmodel.meta.exposure
    assert isinstance(darkexp, DNode)


@pytest.mark.parametrize(
    "model_class",
    (
        datamodels.ImageSourceCatalogModel,
        datamodels.MosaicSourceCatalogModel,
        datamodels.ForcedImageSourceCatalogModel,
        datamodels.ForcedMosaicSourceCatalogModel,
        datamodels.MultibandSourceCatalogModel,
    ),
)
def test_get_column_description(model_class):
    model = model_class.create_fake_data()
    for column in model.source_catalog.columns.values():
        column_def = model.get_column_definition(column.name)
        assert column_def is not None
        if column.unit == "none":
            assert column_def["unit"] == "none"
        else:
            assert u.Unit(column_def["unit"]) == column.unit
        assert column_def["description"] == column.description
        assert np.dtype(column_def["datatype"]) == column.dtype


def test_datamodel_info_search(capsys):
    dm = datamodels.ScienceRawModel.create_fake_data()
    dm.info(max_rows=200)
    captured = capsys.readouterr()
    assert "optical_element" in captured.out
    result = dm.search("optical_element")
    assert dm.meta.instrument.optical_element in repr(result)
    assert result.node == dm.meta.instrument.optical_element


def test_datamodel_schema_info_values():
    dm = datamodels.ScienceRawModel.create_fake_data()
    info = dm.schema_info("archive_catalog")
    assert "WFIExposure.ra_v1" in info["roman"]["meta"]["pointing"]["ra_v1"]["archive_catalog"].info["destination"]


@pytest.mark.parametrize(
    "name", [name for name in datamodel_names() if not name.startswith("Fps") and not name.startswith("Tvac")]
)
def test_datamodel_schema_info_existence(name):
    # Loop over datamodels that have archive_catalog entries
    if not name.endswith("RefModel"):
        model_class = getattr(datamodels, name)
        model = model_class.create_fake_data()
        info = model.schema_info("archive_catalog")
        for keyword in model.meta.keys():
            # Only DNodes or LNodes need to be canvassed
            if isinstance(model.meta[keyword], DNode | LNode):
                # Ignore metadata schemas that lack archive_catalog entries
                if type(model.meta[keyword]) not in NODES_LACKING_ARCHIVE_CATALOG:
                    assert keyword in info["roman"]["meta"]


@pytest.mark.parametrize("include_arrays", (True, False))
def test_to_flat_dict(include_arrays):
    model = datamodels.ImageModel.create_fake_data()
    if include_arrays:
        assert "roman.data" in model.to_flat_dict()
    else:
        assert "roman.data" not in model.to_flat_dict(include_arrays=False)


def test_dnode_to_flat_dict_matches_model():
    model = datamodels.ImageModel.create_fake_data()

    model_dict = model.to_flat_dict(include_arrays=False)
    node_dict = model._instance.to_flat_dict(include_arrays=False)

    assert {key.removeprefix("roman."): value for key, value in model_dict.items()} == node_dict


@pytest.mark.parametrize("model_class", (datamodels.ImageModel, datamodels.RampModel))
def test_crds_parameters(model_class):
    # CRDS uses meta.exposure.start_time to compare to USEAFTER
    model = model_class.create_fake_data()
    # patch on a value that is valid (a simple type)
    # but isn't under meta. Since it's not under meta
    # it shouldn't be in the crds_pars.
    model["test"] = 42
    crds_pars = model.get_crds_parameters()
    assert "roman.meta.exposure.start_time" in crds_pars
    assert "roman.cal_logs" not in crds_pars
    assert "roman.test" not in crds_pars


def test_model_validate_without_save():
    # regression test for rcal-538
    m = datamodels.ImageModel.create_fake_data(shape=(8, 8))

    # invalidate pointing without using the
    # data model/node api to avoid a validation
    # failure here
    m.meta["pointing"] = {}

    with pytest.raises(ValidationError):
        m.validate()


@pytest.mark.filterwarnings("ignore:ERFA function.*")
@pytest.mark.parametrize("node_class", datamodels.MODEL_REGISTRY.keys())
@pytest.mark.parametrize("correct, model", datamodels.MODEL_REGISTRY.items())
def test_model_only_init_with_correct_node(node_class, correct, model):
    """
    Datamodels should only be initializable with the correct node in the model_registry.
    This checks that it can be initialized with the correct node, and that it cannot be
    with any other node.
    """
    node = node_class.create_fake_data()
    with nullcontext() if node_class is correct else pytest.raises(ValidationError):
        model(node).validate()


@pytest.mark.parametrize(
    "mk_raw",
    [
        lambda: datamodels.ScienceRawModel.create_fake_data(shape=(2, 8, 8)),
        lambda: datamodels.TvacModel.create_fake_data(shape=(2, 8, 8)),
        lambda: datamodels.FpsModel.create_fake_data(shape=(2, 8, 8)),
        lambda: datamodels.RampModel.create_fake_data(shape=(2, 8, 8)),
    ],
)
def test_ramp_from_science_raw(mk_raw):
    raw = mk_raw()
    with pytest.warns(DeprecationWarning, match="from_science_raw is deprecated"):
        ramp = datamodels.RampModel.from_science_raw(raw)
    for key in ramp:
        if not hasattr(raw, key):
            continue

        ramp_value = getattr(ramp, key)
        raw_value = getattr(raw, key)
        if isinstance(ramp_value, np.ndarray):
            assert_array_equal(ramp_value, raw_value.astype(ramp_value.dtype))

        elif key == "meta":
            ramp_meta = ramp_value.to_flat_dict(include_arrays=False, recursive=True)
            raw_meta = raw_value.to_flat_dict(include_arrays=False, recursive=True)
            for meta_key in ramp_meta:
                if meta_key == "model_type":
                    ramp_value[meta_key] = ramp.__class__.__name__
                    raw_value[meta_key] = raw.__class__.__name__
                    continue
                elif meta_key == "cal_step":
                    continue
                if meta_key in raw_meta:
                    assert ramp_meta[meta_key] == raw_meta[meta_key]

        elif isinstance(ramp_value, DNode):
            assert_node_equal(ramp_value, raw_value)

        else:
            raise ValueError(f"Unexpected type {type(ramp_value)}, {key}")  # pragma: no cover

    # Check that resultantdq gets copied to groupdq
    if hasattr(raw, "resultantdq"):
        assert hasattr(ramp, "groupdq")
        assert not hasattr(ramp, "resultantdq")


def test_science_raw_missing_required():
    """Test that from_science_raw does not fill in required but missing values"""
    raw = datamodels.ScienceRawModel.create_fake_data()
    del raw.meta.exposure._data["hga_move"]
    with pytest.warns(DeprecationWarning, match="from_science_raw is deprecated"):
        ramp = datamodels.RampModel.from_science_raw(raw)
    assert "hga_move" not in raw.meta.exposure
    with pytest.raises(ValidationError, match="hga_move"):
        ramp.validate()


def test_science_raw_from_tvac_raw_invalid_input():
    """Test for invalid input"""
    model = datamodels.RampModel.create_fake_data()
    with pytest.raises(ValueError), pytest.warns(DeprecationWarning, match="from_tvac_raw is deprecated"):
        _ = datamodels.ScienceRawModel.from_tvac_raw(model)


@pytest.mark.parametrize(
    "mk_tvac",
    [
        lambda: datamodels.ScienceRawModel.create_fake_data(shape=(2, 8, 8)),
        lambda: datamodels.TvacModel.create_fake_data(shape=(2, 8, 8)),
        lambda: datamodels.FpsModel.create_fake_data(shape=(2, 8, 8)),
    ],
)
def test_science_raw_from_tvac_raw(mk_tvac):
    """Test conversion from expected inputs"""
    tvac = mk_tvac()
    tvac.meta.statistics = {"mean_counts_per_second": 1}

    with pytest.warns(DeprecationWarning, match="from_tvac_raw is deprecated"):
        raw = datamodels.ScienceRawModel.from_tvac_raw(tvac)
    for key in raw:
        if not hasattr(tvac, key):
            continue

        raw_value = getattr(raw, key)
        tvac_value = getattr(tvac, key)
        if isinstance(raw_value, np.ndarray):
            assert_array_equal(raw_value, tvac_value.astype(raw_value.dtype))

        elif key == "meta":
            raw_meta = raw_value.to_flat_dict(include_arrays=False, recursive=True)
            tvac_meta = tvac_value.to_flat_dict(include_arrays=False, recursive=True)
            for meta_key in raw_meta:
                if meta_key == "model_type":
                    raw_value[meta_key] = raw.__class__.__name__
                    tvac_value[meta_key] = tvac.__class__.__name__
                    continue
                elif meta_key == "cal_step":
                    continue
                if meta_key in tvac_meta:
                    assert raw_meta[meta_key] == tvac_meta[meta_key]

        elif isinstance(raw_value, DNode):
            assert_node_equal(raw_value, tvac_value)

        else:
            raise ValueError(f"Unexpected type {type(raw_value)}, {key}")  # pragma: no cover

    # If tvac/fps, check that statistics are handled properly
    if isinstance(tvac, datamodels.TvacModel | datamodels.FpsModel):
        assert hasattr(raw, "extras")
        assert hasattr(raw.extras, "tvac")
        assert hasattr(raw.extras.tvac, "meta")
        assert hasattr(raw.extras.tvac.meta, "statistics")
        assert raw.extras.tvac.meta.statistics == tvac.meta.statistics


@pytest.mark.parametrize("model_class", datamodels.MODEL_REGISTRY.values())
def test_datamodel_construct_like_from_like(model_class):
    """
    This is a regression test for the issue reported issue #51.

    Namely, if one passes a datamodel instance to the constructor for the datamodel
    of the same type as the instance, an error should not be raised (#51 reports an
    error being raised).

    Based on the discussion in PR #52, this should return exactly the same instance object
    that was passed to the constructor. i.e. it should not return a copy of the instance.
    """

    # Create a model
    model = model_class.create_fake_data()

    # Modify _iscopy as it will be reset to False by initializer if called incorrectly
    model._iscopy = "foo"

    # Pass model instance to model constructor
    new_model = model_class(model)
    assert new_model is model
    assert new_model._iscopy == "foo"  # Verify that the constructor didn't override stuff


def test_datamodel_save_filename(tmp_path):
    """Test that the filename is updated on the saved datamodel"""
    filename = tmp_path / "fancy_filename.asdf"
    ramp = datamodels.RampModel.create_fake_data()
    assert ramp.meta.filename != filename.name

    ramp.save(filename)
    assert ramp.meta.filename != filename.name

    with datamodels.open(filename) as new_ramp:
        assert new_ramp.meta.filename == filename.name


def test_datamodel_save_file_date(tmp_path, monkeypatch):
    """Test that the file date is updated on the saved datamodel"""

    def mock_time_now():
        return Time("2025-01-01T00:00:00.0", format="isot", scale="utc")

    monkeypatch.setattr(Time, "now", mock_time_now)

    filename = tmp_path / "test.asdf"

    ramp = datamodels.RampModel.create_fake_data()
    assert ramp.meta.file_date == Time("2020-01-01T00:00:00.0", format="isot", scale="utc")

    ramp.save(filename)
    # Check that the file date has not been changed on the current model
    assert ramp.meta.file_date == Time("2020-01-01T00:00:00.0", format="isot", scale="utc")

    # Check that the file date has been updated in the saved model
    with datamodels.open(filename) as new_ramp:
        assert new_ramp.meta.file_date != Time("2020-01-01T00:00:00.0", format="isot", scale="utc")
        assert new_ramp.meta.file_date == Time.now()


@pytest.mark.parametrize(
    "model_class, expect_success",
    [
        # FPS and TVAC datamodels need to be commented out
        # until translation methods are written for the pipeline
        # (datamodels.FpsModel, True),
        (datamodels.RampModel, True),
        (datamodels.ScienceRawModel, True),
        # (datamodels.TvacModel, True),
        (datamodels.MosaicModel, False),
    ],
)
def test_rampmodel_from_science_raw(model_class, expect_success):
    """Test creation of RampModel from raw science/tvac"""
    model = model_class.create_fake_data(
        defaults={"meta": {"calibration_software_version": "1.2.3", "exposure": {"read_pattern": [[1], [2], [3]]}}}
    )
    if expect_success:
        with pytest.warns(DeprecationWarning, match="from_science_raw is deprecated"):
            ramp = datamodels.RampModel.from_science_raw(model)

        assert ramp.meta.calibration_software_version == model.meta.calibration_software_version
        assert ramp.meta.exposure.read_pattern == model.meta.exposure.read_pattern
    else:
        with (
            pytest.raises((ValueError, ValidationError)),
            pytest.warns(DeprecationWarning, match="from_science_raw is deprecated"),
        ):
            datamodels.RampModel.from_science_raw(model)


@pytest.mark.parametrize(
    "model_class",
    [datamodels.FpsModel, datamodels.RampModel, datamodels.ScienceRawModel, datamodels.TvacModel, datamodels.MosaicModel],
)
def test_model_assignment_access_types(model_class):
    """Test assignment and access of model keyword value via keys and dot notation"""
    # Test creation
    model = model_class.create_fake_data(
        defaults={"meta": {"calibration_software_version": "1.2.3", "exposure": {"read_pattern": [[1], [2], [3]]}}}
    )

    assert model["meta"]["filename"] == model.meta["filename"]
    assert model["meta"]["filename"] == model.meta.filename
    assert model.meta.filename == model.meta["filename"]
    assert type(model["meta"]["filename"]) == type(model.meta["filename"])  # noqa: E721
    assert type(model["meta"]["filename"]) == type(model.meta.filename)  # noqa: E721
    assert type(model.meta.filename) == type(model.meta["filename"])  # noqa: E721

    # Test assignment
    model2 = model_class.create_fake_data(defaults={"meta": {"calibration_software_version": "4.5.6"}})

    model.meta["filename"] = type(model.meta.filename)("Roman_keys_test.asdf")
    model2.meta.filename = type(model2.meta.filename)("Roman_dot_test.asdf")

    assert model.validate() is None
    assert model2.validate() is None

    # Test assignment types
    assert type(model["meta"]["filename"]) == type(model2.meta["filename"])  # noqa: E721
    assert type(model["meta"]["filename"]) == type(model2.meta.filename)  # noqa: E721
    assert type(model.meta.filename) == type(model2.meta["filename"])  # noqa: E721


def test_default_array_compression(tmp_path):
    """
    Test that saving a model results in compressed arrays
    for default options.
    """
    fn = tmp_path / "foo.asdf"
    model = datamodels.ImageModel.create_fake_data(shape=(DEFAULT_ARRAY_INLINE_THRESHOLD + 1, 1))
    model.save(fn)
    with asdf.open(fn) as af:
        assert af.get_array_compression(af["roman"]["data"]) == "lz4"


@pytest.mark.parametrize("compression", [None, "bzp2"])
def test_array_compression_override(tmp_path, compression):
    """
    Test that providing a compression argument changes the
    array compression.
    """
    fn = tmp_path / "foo.asdf"
    model = datamodels.ImageModel.create_fake_data(shape=(DEFAULT_ARRAY_INLINE_THRESHOLD + 1, 1))
    model.save(fn, all_array_compression=compression)
    with asdf.open(fn) as af:
        assert af.get_array_compression(af["roman"]["data"]) == compression


@pytest.mark.parametrize("storage", ["inline", "internal", "external"])
def test_array_storage_override(tmp_path, storage):
    """
    Test that providing a compression argument changes the
    array compression.
    """
    fn = tmp_path / "foo.asdf"
    model = datamodels.ImageModel.create_fake_data(shape=(DEFAULT_ARRAY_INLINE_THRESHOLD + 1, 1))
    model.save(fn, all_array_storage=storage)
    with asdf.open(fn) as af:
        assert af.get_array_storage(af["roman"]["data"]) == storage


@pytest.mark.parametrize(
    "threshold, shape, storage",
    [
        (100, (10, 1), "inline"),
        (100, (100, 1), "internal"),
        (None, (DEFAULT_ARRAY_INLINE_THRESHOLD // 10, 1), "inline"),
        (None, (DEFAULT_ARRAY_INLINE_THRESHOLD * 2, 1), "internal"),
    ],
)
def test_array_inline_threshold(tmp_path, threshold, shape, storage):
    """
    Test a provided array_inline_threshold is respected or the default is used.
    """
    fn = tmp_path / "foo.asdf"
    # thresholds are in bytes, assuming data is 4 bytes per element
    with asdf.config_context() as cfg:
        cfg.array_inline_threshold = threshold
        model = datamodels.ImageModel.create_fake_data(shape=shape)
        model.save(fn)
        with asdf.open(fn) as af:
            assert af.get_array_storage(af["roman"]["data"]) == storage


def test_wcs_array_inline(tmp_path):
    """
    Test that saving a file with a wcs with an array results in that array inline.
    """
    fn = tmp_path / "foo.asdf"
    model = datamodels.ImageModel.create_fake_data()

    # make a WCS with a model containing an array
    transform = models.AffineTransformation2D([[1, 0], [0, 1]])

    detector_frame = coordinate_frames.Frame2D(name="detector", axes_names=("x", "y"), unit=(u.pix, u.pix))
    sky_frame = coordinate_frames.CelestialFrame(reference_frame=coordinates.ICRS(), name="icrs", unit=(u.deg, u.deg))
    model.meta.wcs = WCS(
        [
            (detector_frame, transform),
            (sky_frame, None),
        ]
    )
    model.save(fn)

    # load just the YAML from the ASDF file
    wcs_tree = asdf.util.load_yaml(fn, tagged=True)["roman"]["meta"]["wcs"]

    # Check for inline data (ndarray tagged items contain "data" and not "source")
    for node in asdf.treeutil.iter_tree(wcs_tree):
        tag = asdf.tagged.get_tag(node)
        if not tag or "/ndarray-" not in tag:
            continue
        assert "data" in node

    # Also check that the WCS is functional with no ASDF blocks
    wcs = asdf.yamlutil.tagged_tree_to_custom_tree(wcs_tree, asdf.AsdfFile())
    assert wcs.pixel_to_world_values(1, 1)


def test_apcorr_none_array():
    """
    Check that ApcorrRefModel data arrays can be None.
    """
    m = datamodels.ApcorrRefModel.create_fake_data()
    m.data.GRISM = {}
    # data uses a pattern property so no need to test all
    for name in ("ap_corrections", "ee_fractions", "ee_radii", "sky_background_rin", "sky_background_rout"):
        setattr(m.data.GRISM, name, None)
    assert m.validate() is None


def test_wfi_wcs_from_wcsmodel():
    """Test basic WfiWcsModel creation"""
    model = datamodels.ImageModel.create_fake_data()

    # Give the model's WCS a bounding box.
    model.meta.wcs.bounding_box = ((-0.5, 4087.5), (-0.5, 4087.5))

    # Give the model some alignment results
    model.meta["wcs_fit_results"] = {
        "<rot>": 1.2078100852299566e-05,
        "<scale>": 1.0,
        "center": [-3.090428960153321, -18.122328864329525],
        "fitgeom": "rshift",
        "mae": 0.0017789920274088183,
        "matrix": [[0.9999999999999778, 2.108026272605592e-07], [-2.108026272605592e-07, 0.9999999999999778]],
        "nmatches": 109,
        "proper": True,
        "proper_rot": 1.2078100852299566e-05,
        "rmse": 0.0022859902707182554,
        "rot": [1.2078100852299566e-05, 1.2078100852299566e-05],
        "scale": [1.0, 1.0],
        "shift": [0.00017039070698617517, -0.00023752675967125825],
        "skew": 0.0,
        "status": "SUCCESS",
    }

    wfi_wcs = datamodels.WfiWcsModel.from_model_with_wcs(model)

    # Perform overall validation. No assert needed; `validate` will raise ValidationError
    wfi_wcs.validate()

    # Test meta copied from input model
    for key in wfi_wcs.meta:
        wfi_wcs_value = getattr(wfi_wcs.meta, key)
        model_value = getattr(model.meta, key)
        if isinstance(wfi_wcs_value, str | Time):
            assert wfi_wcs_value == model_value
        else:
            assert_node_equal(wfi_wcs_value, model_value)

    # Test wcs fidelity
    border = 4.0  # Default extra border for L1
    model_corner = model.meta.wcs.pixel_to_world(0.0, 0.0)
    wfi_wcs_corner = wfi_wcs.wcs_l1.pixel_to_world(border, border)  # Extra border due to being L1
    assert model_corner.separation(wfi_wcs_corner).value <= 1e-7

    model_bb = model.meta.wcs.bounding_box
    wfi_wcs_bb = wfi_wcs.wcs_l1.bounding_box
    assert model_bb[0][1] + 2 * border == wfi_wcs_bb[0][1]
    assert model_bb[1][1] + 2 * border == wfi_wcs_bb[1][1]


def test_wfi_wcs_no_wcs(caplog):
    """Test providing an ImageModel without a wcs produces a valid WfiWcsModel with no wcses."""
    model = datamodels.ImageModel.create_fake_data()
    model.meta.wcs = None

    wfi_wcs = datamodels.WfiWcsModel.from_model_with_wcs(model)
    assert wfi_wcs.validate() is None

    assert not hasattr(wfi_wcs, "wcs_l1")

    assert not hasattr(wfi_wcs, "wcs_l2")

    assert "Model has no WCS defined" in caplog.text


def test_deepcopy_after_use():
    """
    Test that nodes constructed from using models can be copied

    See: https://github.com/spacetelescope/roman_datamodels/issues/486
    """
    m = datamodels.ImageModel()
    m.meta = {}
    deepcopy(m.meta)


@pytest.mark.parametrize("model", datamodels.MODEL_REGISTRY.values())
def test_create_minimal(model):
    """Test that create_minimal produces a model instance"""
    m = model.create_minimal()
    assert isinstance(m, model)


@pytest.mark.parametrize("model", datamodels.MODEL_REGISTRY.values())
def test_create_fake_data(model):
    """Test that create_fake_data produces a valid model instance"""
    m = model.create_fake_data()
    assert isinstance(m, model)
    assert m.validate() is None


@pytest.mark.parametrize("tag, node_class", NODE_CLASSES_BY_TAG.items())
def test_create_tag(tag, node_class):
    """Test that we can create a node for every registered tag"""

    node = node_class.create_minimal(tag=tag)
    if node is not _NO_VALUE:
        assert node._read_tag == tag

    node = node_class.create_fake_data(tag=tag)
    if node is not _NO_VALUE:
        assert node._read_tag == tag


@pytest.mark.parametrize("model", datamodels.MODEL_REGISTRY.values())
def test_no_hidden(model):
    """Test that no hidden attributes are allowed"""
    m = model.create_minimal()
    with pytest.raises(AttributeError, match=r"Cannot set private attribute.*"):
        m._foo = "bar"  # Add a hidden attribute


@pytest.mark.parametrize("model", datamodels.MODEL_REGISTRY.values())
def test_delattr(model):
    """Test that delattr works as expected"""
    m = model.create_minimal()

    m.foo = "bar"
    assert hasattr(m, "foo")

    del m.foo
    assert not hasattr(m, "foo")


@pytest.mark.parametrize("model", datamodels.MODEL_REGISTRY.values())
def test_slotted(model):
    """Test that the model is slotted as expected"""
    m = model.create_minimal()

    with pytest.raises(AttributeError, match=r"No attribute .*"):
        # slotted object instances do not have a __dict__
        m.__dict__  # noqa: B018


@pytest.mark.parametrize("model", datamodels.MODEL_REGISTRY.values())
def test_create_minimal_copies(model, tmp_path):
    """Test that create_minimal does not retain references to input"""
    fn = tmp_path / "test.asdf"
    fake = model.create_fake_data()
    fake.save(fn)
    with datamodels.open(fn) as opened_model:
        new_model = model.create_minimal(opened_model)
    del opened_model
    gc.collect(2)
    assert new_model.validate() is None


def test_deepcopy_is_deep():
    """
    Test that a deepcopy of a datamodel results in a deep copy.
    """
    model = datamodels.ImageModel.create_fake_data()
    model_copy = deepcopy(model)
    assert model_copy is not model
    assert model_copy.data is not model.data
    assert_node_is_copy(model_copy._instance, model._instance, True)


def test_model_dir():
    """
    Test that dir(model) returns attributes (to allow tab completion)
    """
    model = datamodels.ImageModel.create_fake_data()
    items = dir(model)
    assert "meta" in items
    # also make sure methods are present
    assert "to_flat_dict" in items
    # and nested items
    assert "exposure" in dir(model.meta)


def test_create_from_model_conversion():
    """
    Use create_from_model to convert from one model type to another.
    Check that extra attributes are preserved.
    """
    raw = datamodels.ScienceRawModel.create_fake_data()
    raw.meta.foo = 1
    ramp = datamodels.RampModel.create_from_model(raw)
    assert isinstance(ramp, datamodels.RampModel)
    assert ramp.meta.foo == 1


def test_create_from_model_dict():
    """
    Use create_from_model to construct a model from a non-model (dict).
    """
    model = datamodels.ImageModel.create_from_model({"meta": {"observation": {"visit": 42}}})
    assert isinstance(model, datamodels.ImageModel)

    # Observation tagged node is no longer used
    assert not isinstance(model.meta.observation, Observation)
    assert isinstance(model.meta.observation, DNode)

    assert model.meta.observation.visit == 42


def test_meta_reassignment():
    """
    Test that assigning meta to meta doesn't result in an invalid model.

    Minimal reproducer for https://github.com/spacetelescope/roman_datamodels/issues/581
    """
    model = datamodels.ImageModel.create_fake_data()
    model.meta = model.meta
    assert model.validate() is None


def test_create_from_model_old_tags():
    """
    Use create_from_model to update tags from old to new/default versions.
    """
    old_model_tag = "asdf://stsci.edu/datamodels/roman/tags/wfi_image-1.2.0"
    old_observation_tag = "asdf://stsci.edu/datamodels/roman/tags/observation-1.0.0"
    new_model_tag = WfiImage._default_tag
    new_observation_tag = Observation._default_tag

    # check tags aren't defaults (which is required for this test)
    assert old_model_tag != new_model_tag
    assert old_observation_tag != new_observation_tag

    old_model = datamodels.ImageModel.create_fake_data(tag=old_model_tag)
    assert old_model._instance._read_tag == old_model_tag
    assert old_model.meta.observation._read_tag == old_observation_tag

    converted = datamodels.ImageModel.create_from_model(old_model)
    assert converted.tag == new_model_tag
    # New models should not have a tagged observation node
    assert not isinstance(converted.meta.observation, Observation)
    assert isinstance(converted.meta.observation, DNode)


def test_create_nested_list_default():
    """
    Test that a read_pattern provided to create_fake_data is copied to the produced model.

    read_pattern is used here since the nested list form is different than other metadata.
    """
    read_pattern = [[1], [2], [3]]
    mdl = datamodels.ImageModel.create_fake_data(defaults={"meta": {"exposure": {"read_pattern": read_pattern}}})
    model_value = mdl["meta"]["exposure"]["read_pattern"]
    assert model_value is not read_pattern
    assert not any((a is b for a, b in zip(read_pattern, model_value, strict=True)))
    assert model_value == read_pattern


@pytest.mark.parametrize("method", ["create_minimal", "create_fake_data"])
class TestRomanDatamodelCreatorDefaults:
    """
    Tests for the `defaults` argument to `create_minimal` and `create_fake_data`
    methods of the romancal data products datamodels
    """

    def test_no_modify_input_defaults(self, method):
        defaults = {"foo": "bar"}
        truth = deepcopy(defaults)

        if method == "create_minimal":
            datamodels.ImageModel.create_minimal(defaults=defaults)
        else:
            datamodels.ImageModel.create_fake_data(defaults=defaults)

        assert defaults == truth, "Input defaults dictionary was modified"

    @pytest.mark.parametrize(
        "meta",
        [
            {"calibration_software_name": "TestCAL"},
            {"file_date": Time("2025-09-21T00:00:00.0", format="isot", scale="utc")},
            {"origin": "IPAC/SSC"},
        ],
    )
    def test_respect_input_defaults(self, method, meta):
        defaults = {"meta": meta}

        if method == "create_minimal":
            mdl = datamodels.ImageModel.create_minimal(defaults=defaults)
            default_mdl = datamodels.ImageModel.create_minimal()
        else:
            mdl = datamodels.ImageModel.create_fake_data(defaults=defaults)
            default_mdl = datamodels.ImageModel.create_fake_data()

        for key, value in meta.items():
            # Sanity check to show the chosen test data is different from the default
            assert getattr(default_mdl.meta, key) != value
            assert getattr(mdl.meta, key) == value, f"meta.{key} was not set to input default"


def test_time_representation():
    """
    # Ensure times are converted to ISOT format in flatten_data()
    """
    # Create Model
    im_model = datamodels.ImageModel.create_fake_data()
    # Create Node
    im_node = WfiImage.create_fake_data()

    vst_time = Time(58849, format="mjd")

    # Set the file_date to the test time and flatten
    im_model.meta.file_date = vst_time
    im_model_flat = im_model.to_flat_dict()
    im_node.meta.file_date = vst_time
    im_node_flat = im_node.to_flat_dict()

    # Test that file_date was converted to the correct format
    assert datetime.datetime.fromisoformat(str(im_model_flat["roman.meta.file_date"]))
    assert datetime.datetime.fromisoformat(str(im_node_flat["meta.file_date"]))

    # Ensure that file_date has the correct value
    assert vst_time.isot == im_model_flat["roman.meta.file_date"]
    assert vst_time.isot == im_node_flat["meta.file_date"]
