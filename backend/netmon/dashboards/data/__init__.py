"""[dash-D1] Batch data engine of dashboards (api.md § [dash-D1] Batch data).

`engine.compute` evaluates the widgets of one definition for one principal: concurrently,
within the time budget (`pending` otherwise), cached per widget, capped in size. One module per
widget family computes `WidgetResult`s from the inventory (`services.status.load_inventory`)
and the same tables the sensor pages read, so a widget shows exactly what the sensor page shows.
"""
