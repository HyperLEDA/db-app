from typing import Any, override

from astropy import units as u

from app.catalogs import layer2
from app.dataapi import model
from app.dataapi.responders import interface
from app.lib import astronomy
from app.specs import dataapi as spec

DATA_SCHEMA = spec.Schema(
    units=spec.Units(
        coordinates=spec.CoordinateUnits(
            equatorial=spec.EquatorialCoordinatesUnits(
                ra="deg",
                dec="deg",
                e_ra="arcsec",
                e_dec="arcsec",
            ),
            galactic=spec.GalacticCoordinatesUnits(
                lon="deg",
                lat="deg",
                e_lon="arcsec",
                e_lat="arcsec",
            ),
            supergalactic=spec.SupergalacticCoordinatesUnits(
                lon="deg",
                lat="deg",
                e_lon="arcsec",
                e_lat="arcsec",
            ),
        ),
        corrected_cz={},
        distance=spec.DistanceUnits(d="Mpc", e_d="Mpc"),
    )
)

VELOCITY_SCHEMA = spec.AbsoluteVelocityUnits(
    v="km/s",
    e_v="km/s",
)


def _coordinates_from_objects(obj: model.ObjectsCatalog) -> spec.Coordinates | None:
    if (
        obj.ra is None
        or obj.e_ra is None
        or obj.dec is None
        or obj.e_dec is None
        or obj.galactic_l is None
        or obj.galactic_b is None
        or obj.sgl is None
        or obj.sgb is None
    ):
        return None
    eq_e_ra = astronomy.to(obj.e_ra * u.Unit("deg"), "arcsec")
    eq_e_dec = astronomy.to(obj.e_dec * u.Unit("deg"), "arcsec")
    return spec.Coordinates(
        equatorial=spec.EquatorialCoordinates(ra=obj.ra, dec=obj.dec, e_ra=eq_e_ra, e_dec=eq_e_dec),
        galactic=spec.GalacticCoordinates(lon=obj.galactic_l, lat=obj.galactic_b, e_lon=eq_e_ra, e_lat=eq_e_dec),
        supergalactic=spec.SupergalacticCoordinates(lon=obj.sgl, lat=obj.sgb, e_lon=eq_e_ra, e_lat=eq_e_dec),
    )


def _redshift_from_cz(cz: float, e_cz: float) -> spec.Redshift:
    return spec.Redshift(
        z=astronomy.heliocentric_cz_to_z(cz * u.Unit("km/s")),
        e_z=astronomy.heliocentric_cz_to_z(e_cz * u.Unit("km/s")),
    )


def _geometry_spec(
    a25: float | None,
    b25: float | None,
    pa25: float | None,
    a_re: float | None,
    b_re: float | None,
    pa_re: float | None,
) -> spec.Geometry:
    return spec.Geometry(a25=a25, b25=b25, pa25=pa25, a_re=a_re, b_re=b_re, pa_re=pa_re)


def _geometry_from_catalog(geometry: layer2.GeometryCatalogObject) -> spec.Geometry:
    return _geometry_spec(geometry.a25, geometry.b25, geometry.pa25, geometry.a_re, geometry.b_re, geometry.pa_re)


def _geometry_from_model(geometry: model.GeometryCatalog) -> spec.Geometry:
    return _geometry_spec(geometry.a25, geometry.b25, geometry.pa25, geometry.a_re, geometry.b_re, geometry.pa_re)


def _photometry_total_measurement(measurement: model.PhotometryTotalMeasurement) -> spec.PhotometryTotalMeasurement:
    return spec.PhotometryTotalMeasurement(
        band=measurement.band,
        magsys=measurement.magsys,
        wavelength=measurement.wavelength,
        mag=measurement.mag,
        e_mag=measurement.e_mag,
    )


def _velocities_from_stored(
    velocities: dict[str, model.Velocity],
    catalog_schema: spec.Schema,
) -> dict[str, spec.AbsoluteVelocity]:
    result: dict[str, spec.AbsoluteVelocity] = {}
    for key, measurement in velocities.items():
        catalog_schema.units.corrected_cz[key] = VELOCITY_SCHEMA
        result[key] = spec.AbsoluteVelocity(v=measurement.v, e_v=measurement.e_v)
    return result


class StructuredResponder(interface.ObjectResponder):
    @override
    def build_response_from_catalog(self, objects: list[layer2.Layer2Object]) -> Any:
        catalog_schema = DATA_SCHEMA
        pgc_objects = []

        for obj in objects:
            result = spec.Catalogs()

            objects_catalog = obj.get(layer2.ObjectsCatalogObject)
            if objects_catalog is not None:
                result.designation = spec.Designation(name=objects_catalog.name)
                if objects_catalog.objtype is not None:
                    result.nature = spec.Nature(type_name=objects_catalog.objtype)
                result.coordinates = _coordinates_from_objects(
                    model.ObjectsCatalog(
                        name=objects_catalog.name,
                        objtype=objects_catalog.objtype,
                        ra=objects_catalog.ra,
                        e_ra=objects_catalog.e_ra,
                        dec=objects_catalog.dec,
                        e_dec=objects_catalog.e_dec,
                        galactic_l=objects_catalog.l,
                        galactic_b=objects_catalog.b,
                        sgl=objects_catalog.sgl,
                        sgb=objects_catalog.sgb,
                        ebv=objects_catalog.ebv,
                    )
                )

            redshift = obj.get(layer2.RedshiftCatalogObject)
            if redshift is not None:
                result.redshift = _redshift_from_cz(redshift.cz, redshift.e_cz)

            if (morphology := obj.get(layer2.MorphologyCatalogObject)) is not None:
                result.morphology = spec.Morphology(t=morphology.t, em=morphology.em, ep=morphology.ep)

            if (geometry := obj.get(layer2.GeometryCatalogObject)) is not None:
                result.geometry = _geometry_from_catalog(geometry)

            pgc_objects.append(spec.PGCObject(pgc=obj.pgc, catalogs=result))

        return spec.QuerySimpleResponse(objects=pgc_objects, schema=catalog_schema)

    @staticmethod
    def build_response(objects: list[model.Layer2Object]) -> Any:
        catalog_schema = DATA_SCHEMA
        pgc_objects: list[spec.PGCObject] = []

        for obj in objects:
            catalogs = spec.Catalogs()

            if obj.catalogs.additional_designations is not None:
                catalogs.additional_designations = [
                    spec.AdditionalDesignation(
                        name=ad.name,
                        source=spec.Source(
                            bibcode=ad.source.bibcode,
                            title=ad.source.title,
                            authors=ad.source.authors,
                            year=ad.source.year,
                        ),
                    )
                    for ad in obj.catalogs.additional_designations.names
                ]

            if obj.catalogs.objects is not None:
                catalogs.designation = spec.Designation(name=obj.catalogs.objects.name)
                if obj.catalogs.objects.objtype is not None:
                    catalogs.nature = spec.Nature(type_name=obj.catalogs.objects.objtype)
                catalogs.coordinates = _coordinates_from_objects(obj.catalogs.objects)

            if obj.catalogs.redshift is not None:
                redshift = obj.catalogs.redshift
                catalogs.redshift = _redshift_from_cz(redshift.cz, redshift.e_cz)

            if obj.catalogs.morphology is not None:
                catalogs.morphology = spec.Morphology(
                    t=obj.catalogs.morphology.t,
                    em=obj.catalogs.morphology.em,
                    ep=obj.catalogs.morphology.ep,
                )

            if obj.catalogs.geometry is not None:
                catalogs.geometry = _geometry_from_model(obj.catalogs.geometry)

            if obj.catalogs.notes is not None:
                catalogs.notes = [
                    spec.NoteEntry(
                        note=note.note,
                        source=spec.Source(
                            bibcode=note.source.bibcode,
                            title=note.source.title,
                            authors=note.source.authors,
                            year=note.source.year,
                        ),
                    )
                    for note in obj.catalogs.notes.notes
                ]

            if obj.catalogs.photometry is not None:
                catalogs.photometry = [
                    _photometry_total_measurement(measurement) for measurement in obj.catalogs.photometry.measurements
                ]

            if obj.catalogs.corrected_photometry is not None:
                catalogs.corrected_photometry = [
                    _photometry_total_measurement(measurement)
                    for measurement in obj.catalogs.corrected_photometry.measurements
                ]

            if obj.catalogs.corrected_cz:
                catalogs.corrected_cz = _velocities_from_stored(obj.catalogs.corrected_cz, catalog_schema)

            if obj.catalogs.distance is not None:
                catalogs.distance = [
                    spec.DistanceMeasurement(
                        method=measurement.method,
                        indicator=measurement.indicator,
                        d=measurement.d,
                        e_d=measurement.e_d,
                    )
                    for measurement in obj.catalogs.distance.measurements
                ]

            pgc_objects.append(spec.PGCObject(pgc=obj.pgc, catalogs=catalogs))

        return spec.QuerySimpleResponse(objects=pgc_objects, schema=catalog_schema)
