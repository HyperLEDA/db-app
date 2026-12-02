from app.catalogs.layer2 import (
    additional_designations,
    corrected_photometry,
    geometry,
    interface,
    morphology,
    note,
    objects,
    photometry_total,
    redshift,
    velocity,
)

_CATALOG_OBJECT_TYPES: dict[interface.Catalog, type[interface.CatalogObject]] = {
    interface.Catalog.ADDITIONAL_DESIGNATIONS: additional_designations.AdditionalDesignationsCatalogObject,
    interface.Catalog.REDSHIFT: redshift.RedshiftCatalogObject,
    interface.Catalog.VELOCITY: velocity.VelocityCatalogObject,
    interface.Catalog.MORPHOLOGY: morphology.MorphologyCatalogObject,
    interface.Catalog.GEOMETRY: geometry.GeometryCatalogObject,
    interface.Catalog.OBJECTS: objects.ObjectsCatalogObject,
    interface.Catalog.NOTE: note.NoteCatalogObject,
    interface.Catalog.PHOTOMETRY__TOTAL: photometry_total.PhotometryTotalCatalogObject,
    interface.Catalog.CORRECTED_PHOTOMETRY: corrected_photometry.CorrectedPhotometryCatalogObject,
}


def get_catalog_object_type(catalog: interface.Catalog) -> type[interface.CatalogObject]:
    try:
        return _CATALOG_OBJECT_TYPES[catalog]
    except KeyError as e:
        raise ValueError(f"Unknown catalog: {catalog}") from e
