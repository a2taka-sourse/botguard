// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import {MorphoBlueFlashLiquidator, IMorpho, IERC20} from "../src/MorphoBlueFlashLiquidator.sol";

interface Vm {
    function createSelectFork(string calldata urlOrAlias) external returns (uint256);
    function prank(address msgSender) external;
    function startPrank(address msgSender) external;
    function stopPrank() external;
    function deal(address who, uint256 newBalance) external;
    function expectRevert(bytes4 revertData) external;
    function mockCall(address callee, bytes calldata data, bytes calldata returnData) external;
    function clearMockedCalls() external;
}

interface IMorphoFull {
    function idToMarketParams(bytes32 id) external view returns (IMorpho.MarketParams memory);
    function supplyCollateral(IMorpho.MarketParams memory marketParams, uint256 assets, address onBehalf, bytes calldata data) external;
    function borrow(IMorpho.MarketParams memory marketParams, uint256 assets, uint256 shares, address onBehalf, address receiver) external returns (uint256, uint256);
}

interface IMorphoOracle {
    function price() external view returns (uint256);
}

interface IWETH {
    function deposit() external payable;
    function approve(address spender, uint256 amount) external returns (bool);
}

contract MorphoBlueFlashLiquidatorTest {
    Vm constant vm = Vm(address(uint160(uint256(keccak256("hevm cheat code")))));

    address constant MORPHO       = 0x6c247b1F6182318877311737BaC0844bAa518F5e;
    address constant UNIV3_ROUTER = 0xE592427A0AEce92De3Edee1F18E0157C05861564;
    address constant WETH         = 0x82aF49447D8a07e3bd95BD0d56f35241523fBab1;
    address constant WBTC         = 0x2f2a2543B76A4166549F7aaB2e75Bef0aefC5B0f;
    address constant WSTETH       = 0x5979D7b546E38E414F7E9822514be443A4800529;
    address constant USDC         = 0xaf88d065e77c8cC2239327C5EDb3A432268e5831;
    address constant USDT         = 0xFd086bC7CD5C481DCC9C85ebE478A1C0b69FCbb9;
    address constant BAD_TOKEN    = 0x93b346b6BC2548dA6A1E7d98E9a421B42541425b;

    address constant COLD_VAULT = 0xc01d000000000000000000000000000000000001;
    address constant HOT_EXEC   = 0xe0eC000000000000000000000000000000000002;
    address constant ATTACKER   = 0xbad0000000000000000000000000000000000003;

    // Arbitrum Morpho Blue WETH/USDC 86% LLTV market (verified active market)
    bytes32 constant WETH_USDC_MARKET_ID = 0x5d4b64415f76e66114f45f97e6f29c76511c72f7b1f095676c149746f7c27c6f;

    function _deploy() internal returns (MorphoBlueFlashLiquidator) {
        address[] memory toks = new address[](5);
        toks[0] = WBTC;
        toks[1] = WETH;
        toks[2] = WSTETH;
        toks[3] = USDC;
        toks[4] = USDT;
        return new MorphoBlueFlashLiquidator(MORPHO, UNIV3_ROUTER, COLD_VAULT, HOT_EXEC, toks);
    }

    function test_Morpho_RoleSeparationAndAllowlist() public {
        MorphoBlueFlashLiquidator liq = _deploy();

        vm.prank(HOT_EXEC);
        vm.expectRevert(MorphoBlueFlashLiquidator.OnlyOwner.selector);
        liq.setPaused(true);

        vm.prank(ATTACKER);
        vm.expectRevert(MorphoBlueFlashLiquidator.OnlyMorpho.selector);
        liq.onMorphoLiquidate(100, "");

        IMorpho.MarketParams memory badMp = IMorpho.MarketParams({
            loanToken: BAD_TOKEN,
            collateralToken: WETH,
            oracle: address(0),
            irm: address(0),
            lltv: 86e16
        });

        vm.prank(HOT_EXEC);
        vm.expectRevert(MorphoBlueFlashLiquidator.TokenNotAllowed.selector);
        liq.executeLiquidation(badMp, ATTACKER, 1e18, 0, 1e18, block.timestamp + 60, 500, "", bytes32(0));
    }
}
