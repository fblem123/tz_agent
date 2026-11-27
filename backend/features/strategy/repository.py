from models import StrategyPreset


def list_presets(db):
    return db.query(StrategyPreset).order_by(StrategyPreset.id.desc()).all()


def get_preset(db, preset_id):
    return db.get(StrategyPreset, preset_id)


def insert_preset(db, name, settings):
    row = StrategyPreset(name=name, settings=settings)
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def remove_preset(db, row):
    db.delete(row)
    db.commit()
