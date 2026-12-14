# frozen_string_literal: true

# Run through Rails on an isolated, populated restore only. No network services.
abort "Use an isolated test restore" unless ENV["DELIVERY_VIEWS_TEST_RESTORE"] == "1" &&
                                         ActiveRecord::Base.connection.select_value("SHOW listen_addresses").empty?

def verify(condition, message)
  raise message unless condition

  puts "PASS #{message}"
end

project = Project.find_by!(identifier: "workspace-delivery-art")
runner = File.expand_path("../scripts/openproject_sync_delivery_art_views_runner.rb", __dir__)
ActiveRecord::Base.transaction do
  load runner
  board = Boards::Grid.find_by!(project: project, name: ART_DASHBOARD_BOARD_NAME)
  column = board.widgets.order(:start_column).first!
  query = Query.find(column.options.fetch("queryId"))
  original = query.attributes_before_type_cast
  views = DeliveryViews.new(project)
  filters = [{ status_id: { operator: "=", values: [Status.find_by!(name: "blocked").id.to_s] } }]

  # An operator's standalone list may legitimately use a managed prefix.
  external = views.query!(name: "ART Dashboard / saved by operator", filters: filters)
  writes = []
  listener = lambda do |*args|
    sql = args.last.fetch(:sql)
    writes << sql.split.first if sql.match?(/\A(?:UPDATE|INSERT INTO|DELETE FROM) "(?:grids|grid_widgets|queries)"/)
  end
  ActiveSupport::Notifications.subscribed(listener, "sql.active_record") { load runner }
  verify(writes.empty?, "an unchanged sync performs no board, widget or list writes")
  verify(external.reload.name == "ART Dashboard / saved by operator", "unlinked lists survive sync")

  begin
    project.with_lock(requires_new: true) do
      changed = views.query!(name: query.name, filters: filters)
      verify(changed.id == query.id && changed.reload.filters.map(&:to_hash) == filters, "in-place filter correction")
      views.board!(name: board.name, widgets: [])
      raise "unexpected column removal succeeded"
    end
  rescue RuntimeError => e
    raise unless e.message.start_with?("Unexpected extra column")
  end
  verify(query.reload.attributes_before_type_cast == original, "a rejected board edit rolls back its query update")

  query.update_column(:public, false)
  begin
    DeliveryViews.new(project)
    raise "private list accepted"
  rescue RuntimeError => e
    raise unless e.message.start_with?("Unrecognized or duplicate column")
  end
  verify(!query.reload.public, "private list on a generated board is never made public")
  query.update_column(:public, true)

  pi = Boards::Grid.find_by!(project: project, name: PI_OBJECTIVES_BOARD_NAME)
  saved_ids = pi.contained_queries.ids
  DeliveryViews.new(project).board!(name: pi.name, widgets: [])
  verify(saved_ids.any? && pi.reload.widgets.empty? && Query.where(id: saved_ids).count == saved_ids.size,
         "removing the last PI detaches columns while preserving their lists")
  unnamed = Query.where(project: project, name: "Unnamed list").count
  fresh = DeliveryViews.new(project).board!(name: "Isolated creation", widgets: [{ query: external, filters: filters }])
  verify(fresh.reload.widgets.size == 1 && fresh.widgets.first.options.fetch("queryId") == external.id &&
         Query.where(project: project, name: "Unnamed list").count == unnamed, "no starter column or orphaned list")
  raise ActiveRecord::Rollback
end
