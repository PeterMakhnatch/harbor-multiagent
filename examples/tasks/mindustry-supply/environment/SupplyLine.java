import arc.ApplicationListener;
import arc.Core;
import arc.backend.headless.HeadlessApplication;
import arc.files.Fi;
import arc.util.Time;
import mindustry.Vars;
import mindustry.content.Blocks;
import mindustry.content.Items;
import mindustry.core.GameState;
import mindustry.game.Team;
import mindustry.gen.Building;
import mindustry.gen.Groups;
import mindustry.net.Net;
import mindustry.type.Item;
import mindustry.world.blocks.sandbox.ItemSource.ItemSourceBuild;
import mindustry.world.blocks.storage.StorageBlock.StorageBuild;

import java.io.BufferedReader;
import java.io.IOException;
import java.io.InputStreamReader;
import java.io.PrintStream;
import java.io.UncheckedIOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;

public final class SupplyLine {
    private static final int DEADLINE = 180;
    private static final int END = 360;
    private static final int[][] LAYOUTS = {
        {0, 1, 2}, {0, 2, 1}, {1, 0, 2},
        {1, 2, 0}, {2, 0, 1}, {2, 1, 0}
    };

    private static void initialize(Fi data) {
        Core.settings.setDataDirectory(data);
        Vars.headless = true;
        Vars.loadLocales = false;
        Vars.skipModCode = true;
        Vars.net = new Net(null);
        Vars.init();
        Vars.content.createBaseContent();
        Vars.content.init();
        Time.setDeltaProvider(() -> 1f);
    }

    private static String inventory(StorageBuild receiver) {
        return "[" + receiver.items.get(Items.copper) + ","
            + receiver.items.get(Items.lead) + ","
            + receiver.items.get(Items.graphite) + "]";
    }

    private static String simulate(int layout, int lane, int release) {
        if (layout < 0 || layout >= LAYOUTS.length || lane < -1 || lane > 2
            || release < 0 || release > DEADLINE) {
            throw new IllegalArgumentException("invalid supply request");
        }

        Vars.world.clearBuildings();
        Groups.clear();
        Building.sleepingEntities = 0;
        Time.clear();
        Time.setInternalTime(0);
        Vars.state = new GameState();
        Vars.state.rules.waves = false;
        Vars.state.rules.waveTeam = Team.derelict;
        Vars.state.rules.canGameOver = false;
        Vars.state.rules.fog = false;

        Item[] materials = {Items.copper, Items.lead, Items.graphite};
        ItemSourceBuild[] sources = new ItemSourceBuild[3];
        Vars.world.loadGenerator(13, 13, tiles -> {
            tiles.fill();
            tiles.eachTile(tile -> tile.setFloor(Blocks.stone.asFloor()));
            tiles.getn(6, 8).setBlock(Blocks.vault, Team.sharded, 0);
            for (int i = 0; i < sources.length; i++) {
                int x = 5 + i;
                tiles.getn(x, 3).setBlock(Blocks.itemSource, Team.sharded, 0);
                sources[i] = (ItemSourceBuild) tiles.getn(x, 3).build;
                sources[i].configured(null, materials[LAYOUTS[layout][i]]);
                sources[i].enabled = false;
                for (int y = 4; y <= 6; y++) {
                    tiles.getn(x, y).setBlock(Blocks.conveyor, Team.sharded, 1);
                }
            }
        });
        StorageBuild receiver = (StorageBuild) Vars.world.build(6, 8);
        if (receiver.items.total() != 0) {
            throw new IllegalStateException("receiver is not empty");
        }

        String atDeadline = null;
        for (int tick = 0; tick < END; tick++) {
            if (lane >= 0 && tick == release) {
                sources[lane].enabled = true;
            }
            Time.update();
            Vars.state.tick = tick + 1;
            Groups.build.update();
            if (tick + 1 == DEADLINE) {
                atDeadline = inventory(receiver);
            }
        }
        return "{\"deadline_tick\":" + DEADLINE + ",\"end_tick\":" + END
            + ",\"at_deadline\":" + atDeadline + ",\"at_end\":" + inventory(receiver) + "}";
    }

    private static void serve(PrintStream protocol) throws IOException {
        Fi data = new Fi(Files.createTempDirectory("mindustry-supply-").toFile());
        try {
            initialize(data);
            try (BufferedReader input = new BufferedReader(
                new InputStreamReader(System.in, StandardCharsets.UTF_8))) {
                String row;
                while ((row = input.readLine()) != null) {
                    String[] fields = row.trim().split("\\s+");
                    if (fields.length != 3) {
                        throw new IllegalArgumentException("expected layout, lane, release tick");
                    }
                    protocol.println(simulate(Integer.parseInt(fields[0]),
                        Integer.parseInt(fields[1]), Integer.parseInt(fields[2])));
                    if (protocol.checkError()) {
                        throw new IOException("failed to write observation");
                    }
                }
            }
        } finally {
            data.deleteDirectory();
        }
    }

    public static void main(String[] args) {
        PrintStream protocol = System.out;
        System.setOut(System.err);
        new HeadlessApplication(new ApplicationListener() {
            @Override
            public void init() {
                try {
                    serve(protocol);
                } catch (IOException e) {
                    throw new UncheckedIOException(e);
                }
                System.exit(0);
            }
        }, -1f, error -> {
            error.printStackTrace(System.err);
            System.exit(1);
        });
    }
}
